#include <cstdio>
#include "veyra/pipeline/SmartSr.h"
using namespace veyra::pipeline;
int main(){
    int fail=0;
    auto chk=[&](const char* name,const SmartSrAxis& a,double tol){
        const double e=smartSrSelfCheck(a);
        const bool ok=!a.taps.empty()&&e<=tol;
        std::printf("%s taps=%zu selfcheck=%.3e tol=%.1e %s\n",name,a.taps.size(),e,tol,ok?"PASS":"FAIL");
        if(!ok)++fail;
    };
    chk("bilinear 3840->1920",smartSrInverseAxis(3840,1920),1e-3);
    chk("bilinear 3840->2560",smartSrInverseAxis(3840,2560),1e-3);
    chk("bilinear 3840->1280",smartSrInverseAxis(3840,1280),1e-3);
    chk("aligned2x 3840->1920",smartSrInverseAxis(3840,1920,SmartSrScaler::Aligned2x),1e-3);
#ifdef PR702
    chk("lanczos2 3840->1920",smartSrInverseAxis(3840,1920,SmartSrScaler::Lanczos2),5e-2);
    chk("lanczos2 3840->2560",smartSrInverseAxis(3840,2560,SmartSrScaler::Lanczos2),5e-2);
    std::array<uint32_t,256> flat{};flat.fill(10);
    const float w=smartSrHdrWhiteTarget(flat.data(),flat.size());
    std::printf("hdr white target flat histogram=%.1f nits (clamp %.0f..%.0f) %s\n",w,kSmartSrHdrWhite,kSmartSrHdrWhiteMax,(w>=kSmartSrHdrWhite&&w<=kSmartSrHdrWhiteMax)?"PASS":"FAIL");
    if(!(w>=kSmartSrHdrWhite&&w<=kSmartSrHdrWhiteMax))++fail;
#endif
    std::printf("RESULT fail=%d\n",fail);
    return fail;
}
