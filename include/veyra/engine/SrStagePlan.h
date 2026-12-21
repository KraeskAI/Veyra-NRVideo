#pragma once
// The stage-planning facts shared by describeStages() (GraphDescription.h) and the UI status: what a request asks of SR, whether a
// requested double SR really runs at the source size, and which stages the chosen SR can serve. Free of the graph and of D3D12 so
// the Qt bridge can read the same decisions the graph is built from instead of re-deriving them from saved settings.
#include "veyra/engine/EffectChain.h"
#include "veyra/engine/EnhancementSettings.h"
#include "veyra/pipeline/ResolutionPlan.h"

namespace veyra::engine {

struct StageRequest {
    bool nr=false,sr=false,fg=false;
    uint32_t fgMultiplier=2;
    uint32_t width=0,height=0;
    bool stillImage=false;   // image preview/processing: no NR-first order
    bool exportJob=false;    // selected NR size, bounded AMD NR, no present-sink FG/NR-first order
    bool nvidiaAdapter=true;
    bool amdNr=false;        // AMD adapter: NR runs on the lmxxf runtime (no NGX)
    // Raw capture-card or screen frames: nothing compressed for native-size RTX Video SR to repair.
    bool uncompressedSource=false;
    const ChainRuntimeOrder* nodeOrder=nullptr; // paired with this settings transaction
    bool amdAdapter=false;
    bool liveSource=false; // capture, screen and console streams
    pipeline::Extent baseCap{}; // G2b: monitor size when 处理尺寸 follows the display (else invalid)
};

// Both passes must be supported by the graph adapter. FSR still requires a
// video source. An inactive second pass keeps its saved settings.
inline bool dualSrRuns(const EnhancementSettings& s,bool nvidiaAdapter,bool stillImage=false,bool amdAdapter=false,bool liveSource=false){
    return s.dualSrEnabled&&!deblurVideoSr(s.videoSrQuality)&&!deblurVideoSr(s.dualSrQuality)&&
        videoSrRunsOn(s.videoSrQuality,nvidiaAdapter,amdAdapter)&&
        videoSrRunsOn(s.dualSrQuality,nvidiaAdapter,amdAdapter)&&
        videoSrAvailableForSource(s.videoSrQuality,stillImage,liveSource)&&
        videoSrAvailableForSource(s.dualSrQuality,stillImage,liveSource)&&
        !(stillImage&&(lowResolutionMotionSr(s.videoSrQuality)||lowResolutionMotionSr(s.dualSrQuality)));
}
inline pipeline::SrPrescale runningSrPrescale(const EnhancementSettings& s,bool nvidiaAdapter,bool stillImage=false,bool amdAdapter=false,bool liveSource=false){
    return dualSrRuns(s,nvidiaAdapter,stillImage,amdAdapter,liveSource)?s.srPrescale:pipeline::SrPrescale::Off;
}
// Supersampling (user 2026-10-28): one RTX Video SR pass evaluates at its target
// and the result is area-shrunk into srOutput before every later effect. Double
// SR has its own second target, so the shrink is inactive there.
inline pipeline::SrOutput runningSrOutput(const EnhancementSettings& s,bool nvidiaAdapter){
    return nvidiaAdapter&&rtxVideoSr(s.videoSrQuality)&&!deblurVideoSr(s.videoSrQuality)&&!s.dualSrEnabled?s.srOutput:pipeline::SrOutput::Target;
}

// The SR sizing decisions one request makes. describeStages() builds the graph from them and the UI
// status reads the same values, so what the interface says is the plan the graph runs.
struct SrSizingDecision{
    bool srRequested=false,nativeDeblur=false,dualRuns=false;
    pipeline::SrSizing sizing=pipeline::SrSizing::ScaleToTarget;
    pipeline::SrPrescale prescale=pipeline::SrPrescale::Off;
    pipeline::SrOutput output=pipeline::SrOutput::Target;
};
inline SrSizingDecision srSizingDecision(const StageRequest& request,const EnhancementSettings& settings){
    SrSizingDecision d;
    d.srRequested=request.sr&&videoSrAvailableForSource(settings.videoSrQuality,request.stillImage,request.liveSource);
    d.nativeDeblur=d.srRequested&&request.nvidiaAdapter&&deblurVideoSr(settings.videoSrQuality);
    d.sizing=d.nativeDeblur
        ? (request.exportJob&&!request.stillImage?pipeline::SrSizing::SourceThenResize:pipeline::SrSizing::Source)
        : pipeline::SrSizing::ScaleToTarget;
    d.prescale=runningSrPrescale(settings,request.nvidiaAdapter,request.stillImage,request.amdAdapter,request.liveSource);
    d.output=d.nativeDeblur&&request.exportJob&&!settings.dualSrEnabled
        ? settings.srOutput : runningSrOutput(settings,request.nvidiaAdapter);
    d.dualRuns=dualSrRuns(settings,request.nvidiaAdapter,request.stillImage,request.amdAdapter,request.liveSource);
    return d;
}
// Whether the second SR pass really runs at this source size (ResolutionPlan::dualSrApplied). A saved request for double SR
// whose reduction or second target leaves nothing to enlarge keeps the single first result, so it is not "on".
// False when the source extent is not known yet.
inline bool dualSrApplied(const StageRequest& request,const EnhancementSettings& settings){
    const auto d=srSizingDecision(request,settings);
    const pipeline::Extent source{request.width,request.height};
    if(!d.srRequested||!d.dualRuns||d.sizing!=pipeline::SrSizing::ScaleToTarget||!source.valid()||
       !pipeline::validSrTarget(settings.srTarget)||!pipeline::validSrTarget(settings.dualSrTarget)||
       !pipeline::validSrPrescale(d.prescale)||!pipeline::validSrOutput(d.output))return false;
    return pipeline::ResolutionPlan::make(source,true,pipeline::NrSizePolicy::Native,false,0,settings.srTarget,false,0,
        d.prescale,d.output,true,settings.dualSrTarget,{},d.sizing).dualSrApplied;
}
// Content-aware inverse scaling: the settings and sizing facts that stop it, apart from a stage ahead of SR (smartSrBlocked,
// a property of the chain the graph reports). Same order as the status text the interface shows.
enum class DescaleBlock{None,SrOff,Algorithm,StillImage,Export,DualSr,OutputShrink};
inline DescaleBlock contentAwareDescaleBlock(const StageRequest& request,const EnhancementSettings& settings,
                                             const SrSizingDecision& sizing,bool dualApplied){
    if(!request.sr)return DescaleBlock::SrOff;
    if(settings.videoSrQuality!=kVideoSrFsr&&settings.videoSrQuality!=kVideoSrNis)return DescaleBlock::Algorithm;
    if(request.stillImage)return DescaleBlock::StillImage;
    if(request.exportJob)return DescaleBlock::Export;
    if(!sizing.srRequested)return DescaleBlock::SrOff;
    if(dualApplied)return DescaleBlock::DualSr;
    if(sizing.output!=pipeline::SrOutput::Target)return DescaleBlock::OutputShrink;
    return DescaleBlock::None;
}
inline DescaleBlock contentAwareDescaleBlock(const StageRequest& request,const EnhancementSettings& settings){
    return contentAwareDescaleBlock(request,settings,srSizingDecision(request,settings),dualSrApplied(request,settings));
}
// Compression restoration feeds the first SR pass (or, without SR, the reduction/copy to the work texture). RTX video SR
// encodes its own input from the unrestored source and is not given the restored one, so the stage does not run there
// instead of dispatching a result nothing reads.
constexpr bool compressionRestoreFeedsSr(uint32_t quality){return !rtxVideoSr(quality);}
inline bool compressionRestoreRunsWith(const EnhancementSettings& settings,bool stillImage,bool srRuns,uint32_t videoSrQuality){
    return settings.compressionRestoreRuns(stillImage)&&(!srRuns||compressionRestoreFeedsSr(videoSrQuality));
}

// Whether an SR pass runs for this request (describeStages() enableSr). A stage ahead of SR that blocks Smart SR or descale is a
// property of the chain the graph build resolves; it is taken as not blocking here, so this can only over-report SR running.
inline bool srPlannedToRun(const StageRequest& request,const EnhancementSettings& settings){
    const auto d=srSizingDecision(request,settings);
    const pipeline::Extent source{request.width,request.height};
    if(!d.srRequested||!source.valid()||!pipeline::validSrTarget(settings.srTarget)||!pipeline::validSrTarget(settings.dualSrTarget)||
       !pipeline::validSrPrescale(d.prescale)||!pipeline::validSrOutput(d.output)||
       !videoSrRunsOn(settings.videoSrQuality,request.nvidiaAdapter,request.amdAdapter))return false;
    const auto plan=pipeline::ResolutionPlan::make(source,true,pipeline::NrSizePolicy::Native,false,0,settings.srTarget,false,0,
        d.prescale,d.output,d.dualRuns,settings.dualSrTarget,{},d.sizing);
    const bool smartSr=settings.smartSr&&!request.stillImage&&!request.exportJob&&request.nvidiaAdapter&&
        ngxVideoSr(settings.videoSrQuality)&&!plan.dualSrApplied&&d.output==pipeline::SrOutput::Target;
    const bool descale=settings.contentAwareDescale&&
        contentAwareDescaleBlock(request,settings,d,plan.dualSrApplied)==DescaleBlock::None;
    return plan.srApplied||d.nativeDeblur||smartSr||descale;
}
// Compression restoration is switched on and would run, but the chosen SR does not take its output (see compressionRestoreFeedsSr).
inline bool compressionRestoreBlocked(const StageRequest& request,const EnhancementSettings& settings){
    return settings.compressionRestoreRuns(request.stillImage)&&
        !compressionRestoreRunsWith(settings,request.stillImage,srPlannedToRun(request,settings),currentVideoSrQuality(settings.videoSrQuality));
}
}
