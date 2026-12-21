#include "veyra/Log.h"
#include "veyra/engine/EngineController.h"
#include "veyra/ui/QmlPlayerBridge.h"
#include <QApplication>
#include <QDir>
#include <QFile>
#include <QJsonDocument>
#include <QJsonObject>
#include <cstdio>
#include <filesystem>
#include <memory>

namespace {
int checks = 0, failures = 0;
void check(bool condition, const char* message) {
    ++checks;
    if (!condition) ++failures;
    std::printf("%s: %s\n", condition ? "PASS" : "FAIL", message);
}
QJsonObject readPrefs(const QString& directory) {
    QFile file(directory + "/qml-preferences.v1.json");
    if (!file.open(QIODevice::ReadOnly)) return {};
    return QJsonDocument::fromJson(file.readAll()).object();
}
bool anyResearchKey(const QJsonObject& prefs) {
    for (auto it = prefs.begin(); it != prefs.end(); ++it)
        if (it.key().startsWith(QStringLiteral("research"))) return true;
    return false;
}
}

// The AMD research stages (content-aware descale, compression restoration, HDR detail
// restoration) are off in a fresh profile, are written only after the engine accepted a change,
// and come back after a restart. Invalid values never reach the preference file.
int main(int argc, char** argv) {
    QApplication app(argc, argv);
    if (argc != 2) return 2;
    const QString root = app.arguments().at(1);
    if (!QDir::isAbsolutePath(root) || QFile::exists(root) || !QDir().mkpath(root)) return 2;
    const QString profile = root + "/profile";
    if (!veyra::Logger::instance().openFile((root + "/bridge.log").toStdWString(), false)) return 2;

    auto engine = std::make_unique<veyra::engine::EngineController>();
    const auto makeBridge = [&] {
        return std::make_unique<veyra::ui::QmlPlayerBridge>(*engine, std::filesystem::path(profile.toStdWString()));
    };

    {
        auto bridge = makeBridge();
        check(!bridge->contentAwareDescale() && !bridge->compressionRestore() && !bridge->hdrDetailRestore(),
              "fresh profile starts with every research stage off");
        check(bridge->compressionRestoreStrength() == 50 && bridge->hdrDetailRestoreStrength() == 50,
              "fresh profile keeps the default strengths");
        bridge->setPreference(QStringLiteral("recordMultipass"), 1);
        check(!anyResearchKey(readPrefs(profile)), "saving an unrelated preference writes no research key");

        bridge->setContentAwareDescale(true);
        check(!bridge->contentAwareDescale() && !readPrefs(profile).contains(QStringLiteral("researchContentAwareDescale")),
              "content-aware descale without FSR or NIS super resolution is refused and not stored");
        bridge->setCompressionRestoreStrength(101);
        bridge->setCompressionRestoreStrength(-1);
        bridge->setHdrDetailRestoreStrength(101);
        bridge->setHdrDetailRestoreStrength(-1);
        check(bridge->compressionRestoreStrength() == 50 && bridge->hdrDetailRestoreStrength() == 50 && !anyResearchKey(readPrefs(profile)),
              "out-of-range strengths are refused and not stored");

        bridge->setCompressionRestore(true);
        bridge->setCompressionRestoreStrength(80);
        bridge->setHdrDetailRestore(true);
        bridge->setHdrDetailRestoreStrength(30);
        check(bridge->compressionRestore() && bridge->compressionRestoreStrength() == 80 &&
              bridge->hdrDetailRestore() && bridge->hdrDetailRestoreStrength() == 30,
              "accepted changes are readable through the properties");
        const auto prefs = readPrefs(profile);
        check(prefs.value(QStringLiteral("researchCompressionRestore")).toBool() &&
              prefs.value(QStringLiteral("researchCompressionRestoreStrength")).toInt() == 80 &&
              prefs.value(QStringLiteral("researchHdrDetailRestore")).toBool() &&
              prefs.value(QStringLiteral("researchHdrDetailRestoreStrength")).toInt() == 30,
              "accepted changes are written to the preference file");
    }
    {
        auto bridge = makeBridge();
        check(bridge->compressionRestore() && bridge->compressionRestoreStrength() == 80 &&
              bridge->hdrDetailRestore() && bridge->hdrDetailRestoreStrength() == 30 && !bridge->contentAwareDescale(),
              "a restart restores the stages the user switched on");
        const auto status = bridge->researchStageStatus();
        check(status.value(QStringLiteral("descale")).toString().isEmpty() && status.value(QStringLiteral("compression")).toString().isEmpty() &&
              status.value(QStringLiteral("hdrDetail")).toString().isEmpty(),
              "an idle bridge reports nothing to explain for stages that can run");
        check(status.contains(QStringLiteral("descaleAvailable")),
              "the status carries the planned descale eligibility the editor enables its switch from");
        check(!status.value(QStringLiteral("descaleAvailable")).toBool(),
              "an idle bridge on the default (non-FSR, non-NIS) SR reports descale as not eligible");
        int statusNotifications = 0;
        QObject::connect(bridge.get(), &veyra::ui::QmlPlayerBridge::researchStageStatusChanged, [&] { ++statusNotifications; });
        bridge->setCompressionRestoreStrength(65);
        check(statusNotifications > 0, "a settings edit notifies the research stage status, not only a media state change");
        bridge->setCompressionRestoreStrength(80);
        bridge->setCompressionRestoreStrength(0);
        bridge->setHdrDetailRestoreStrength(0);
        const auto zero = bridge->researchStageStatus();
        check(!zero.value(QStringLiteral("compression")).toString().isEmpty() && !zero.value(QStringLiteral("hdrDetail")).toString().isEmpty(),
              "a stage switched on at strength 0 says it is not running");
        bridge->setCompressionRestoreStrength(80);
        bridge->setHdrDetailRestoreStrength(30);
        bridge->setCompressionRestore(false);
        bridge->setHdrDetailRestore(false);
        check(bridge->researchStageStatus().value(QStringLiteral("compression")).toString().isEmpty(),
              "a stage that is off has nothing to explain");
        check(!readPrefs(profile).value(QStringLiteral("researchCompressionRestore")).toBool(true) &&
              !readPrefs(profile).value(QStringLiteral("researchHdrDetailRestore")).toBool(true),
              "switching a stage off is stored");
    }
    {
        auto bridge = makeBridge();
        check(!bridge->compressionRestore() && !bridge->hdrDetailRestore() && !bridge->contentAwareDescale(),
              "a restart after switching off keeps every stage off");
        check(bridge->compressionRestoreStrength() == 80 && bridge->hdrDetailRestoreStrength() == 30,
              "the remembered strengths survive while the stages are off");
    }
    std::printf("research stage preference tests: checks=%d failures=%d\n", checks, failures);
    return failures == 0 ? 0 : 1;
}
