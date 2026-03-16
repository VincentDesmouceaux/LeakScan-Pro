// NetworkRibbonsMetal.mm — Objective‑C++ (C++17 + Cocoa + MetalKit)
//
// VERSION: "Hyper Anim" — rubans 3D + particules + camera spring + pulses réseau
// - Compute→Render (ribbons)
// - Compute (particles, 20k) avec émission pulsée par le risque réseau
// - HUD (texture GPU) + raccourcis complets + inertie souris
// - Triple buffering, MSAA dynamique, wireframe, pause, slow‑mo
//
// Build (macOS):
//   clang++ -std=c++17 -fobjc-arc NetworkRibbonsMetal.mm -o NetworkRibbonsMetal \
//       -framework Cocoa -framework Metal -framework MetalKit -framework Foundation
//
// Run:
//   ./NetworkRibbonsMetal
//
// Controls:
//   A: axes  |  H: HUD  |  F: wireframe  |  M/1/4/8: MSAA  |  P: particules on/off
//   K: pause métriques | Space: pause anim | O: slow‑mo | R: reset caméra
//   Z/W: zoom in  |  S: zoom out  |  Q/←: orbit gauche  |  D/→: orbit droite  |  ↑/↓: inclinaison
//   Souris: glisser gauche=orbite, droit=pan, molette=zoom (inertie)
//
// Env overrides:
//   NM_BASE_URL (default http://127.0.0.1:8000)
//   NM_PERIOD (seconds, e.g. 0.1)
//   NM_AMPY, NM_FREQY, NM_ZAMP, NM_TWIST, NM_HUE (floats)
//   NM_SENS_AMPY, NM_SENS_FREQY, NM_SENS_ZAMP, NM_SENS_TWIST, NM_SENS_HUE (floats)
//   NM_SMOOTH (0..1)

#import <AppKit/AppKit.h>
#import <Metal/Metal.h>
#import <MetalKit/MetalKit.h>
#import <Foundation/Foundation.h>

#include <cmath>
#include <cstdint>
#include <atomic>
#include <mutex>
#include <numeric>
#include <thread>
#include <vector>
#include <map>
#include <string>
#include <sstream>
#include <iomanip>
#include <algorithm>

static bool VERBOSE = true;
static inline void dprint(NSString *fmt, ...) {
    if (!VERBOSE) return;
    va_list args; va_start(args, fmt);
    NSString *s = [[NSString alloc] initWithFormat:fmt arguments:args];
    va_end(args);
    fprintf(stdout, "%s\n", s.UTF8String);
}

static inline double envf(const char *key, double defv) {
    const char *v = getenv(key);
    if (!v) return defv;
    char *end=nullptr; double val = strtod(v,&end);
    if (end==v) return defv; return val;
}
static inline double fval(double x, double defv){ return std::isfinite(x)?x:defv; }
static inline float  fclamp(float x,float a,float b){ return std::max(a, std::min(b, x)); }
static inline double dclamp(double x,double a,double b){ return std::max(a, std::min(b, x)); }
static inline double lerp(double a,double b,double t){ t=dclamp(t,0.0,1.0); return a+(b-a)*t; }

static inline void logMetalFailure(NSString *stage, NSError *err){
    if (!err) {
        dprint(@"[Metal][%@] failed with unknown error", stage ?: @"stage");
        return;
    }
    NSString *msg = err.localizedDescription ?: @"(no description)";
    NSString *compiler = err.userInfo[@"MTLLibraryErrorMessage"];
    NSString *failure = err.userInfo[NSLocalizedFailureReasonErrorKey];
    if (compiler.length > 0) {
        dprint(@"[Metal][%@] %@\n%@", stage ?: @"stage", msg, compiler);
    } else if (failure.length > 0) {
        dprint(@"[Metal][%@] %@\n%@", stage ?: @"stage", msg, failure);
    } else {
        dprint(@"[Metal][%@] %@ (domain=%@ code=%ld userInfo=%@)", stage ?: @"stage", msg, err.domain ?: @"?", (long)err.code, err.userInfo ?: @{});
    }
}
static inline void throwMetalFailure(NSString *stage, NSError *err){
    logMetalFailure(stage, err);
    @throw (err ?: [NSError errorWithDomain:@"NetworkRibbonsMetal" code:-1 userInfo:@{NSLocalizedDescriptionKey: stage ?: @"Metal failure"}]);
}

// ---------------------------------- MSL source ----------------------------------
static NSString * const kMSL = @R"MSL(
#include <metal_stdlib>
using namespace metal;

struct Params { float ampY; float freqY; float zAmp; float twist; float hue; float thickness; float baseY; float time; float pulse; float noise; };

// RIBBON KERNEL: génère un ruban triangle strip (2*N verts)
kernel void make_ribbon(device float3 *pos2 [[buffer(0)]],
                        constant uint  &n   [[buffer(1)]],
                        constant float &t   [[buffer(2)]],
                        device float3 *col2 [[buffer(3)]],
                        constant Params &P  [[buffer(4)]],
                        uint gid [[thread_position_in_grid]])
{
    if (gid >= n) return;
    float u = (float(gid) / max(1.0f, (float)n - 1.0f));
    float x = -1.0 + 2.0 * u;
    float twoPi = 6.28318530718;

    // Animation riche: combos multiphases + pulse réseau + bruit
    float ph1 = twoPi*(x*0.7 + t*0.25*max(P.freqY,0.001));
    float ph2 = twoPi*(x*0.3 - t*0.15*max(P.twist,0.001));
    float ph3 = twoPi*(x*1.2 + t*0.08*max(P.freqY,0.001)*0.5);
    float wob = 0.11*sin(17.0*x + t*3.1 + P.noise*5.0);
    float y = P.ampY * (0.55*sin(ph1) + 0.28*cos(ph2) + 0.17*sin(ph3)) + P.pulse*0.22*sin(twoPi*(u+0.25*t))* (1.0+wob);
    float z = P.zAmp * (sin(twoPi*(u*0.8 + 0.12*t*max(P.twist,0.001))) + 0.25*cos(7.0*u + 1.5*t));
    y += P.baseY;

    // Tangente + section (épaisseur respirante)
    float dxdu = 2.0;
    float dydu = P.ampY * (0.55*cos(ph1)*twoPi*dxdu*0.7 - 0.28*sin(ph2)*twoPi*dxdu*0.3 + 0.17*cos(ph3)*twoPi*dxdu*1.2);
    float dzdu = P.zAmp * cos(twoPi*(u*0.8 + 0.12*t*max(P.twist,0.001))) * twoPi * 0.8;
    float3 C = float3(x, y, z);
    float3 T = normalize(float3(dxdu, dydu, dzdu));
    float3 S = normalize(cross(T, float3(0,1,0)));
    if (length(S) < 1e-5) S = float3(1,0,0);

    float thick = P.thickness * (1.0 + 0.35*sin(6.0*u + 3.0*t + P.pulse*1.2));
    float3 L = C - thick * S;
    float3 R = C + thick * S;
    uint iL = 2*gid; uint iR = iL+1; pos2[iL]=L; pos2[iR]=R;

    // Couleur HSV animée (cyclage + pulse + bruit)
    auto hsv2rgb = [&](float h,float s,float v){
        float c=v*s; float x=c*(1.0 - fabs(fmod(h*6.0,2.0)-1.0)); float m=v-c; float3 r;
        if (h<1.0/6.0) r=float3(c,x,0); else if(h<2.0/6.0) r=float3(x,c,0); else if(h<3.0/6.0) r=float3(0,c,x);
        else if(h<4.0/6.0) r=float3(0,x,c); else if(h<5.0/6.0) r=float3(x,0,c); else r=float3(c,0,x); return r+m; };
    float nz = 0.5 + 0.5*sin(z*2.0 + t*0.7 + P.noise*3.0);
    float nx = 0.5 + 0.5*sin(x*3.0 + t*0.5);
    float hue = fmod(P.hue + 0.25*nz + 0.12*nx + 0.1*P.pulse, 1.0);
    float sat = clamp(0.75 + 0.25*nz, 0.0, 1.0);
    float val = clamp(0.85 + 0.15*nx + 0.25*P.pulse, 0.0, 1.0);
    float3 c = hsv2rgb(hue, sat, val);
    col2[iL]=c; col2[iR]=c;
}

// PARTICLES
struct Particle { float3 pos; float3 vel; float life; float seed; };
struct PartCtrl { float dt; float t; float emit; float3 center; float risk; };

inline float hash11(float p){ return fract(sin(p*127.1)*43758.5453); }
inline float2 hash21(float p){ float x=fract(sin(p*157.3)*43758.5453); float y=fract(sin((p+1.23)*113.7)*30642.123); return float2(x,y); }

kernel void update_particles(device Particle *P [[buffer(0)]],
                             constant uint &N [[buffer(1)]],
                             constant PartCtrl &C [[buffer(2)]],
                             uint gid [[thread_position_in_grid]])
{
    if (gid>=N) return; Particle p = P[gid];
    float seed = p.seed + C.t*0.1;
    // Réinitialisation si mort
    if (p.life<=0.001){
        float2 r = hash21(gid*13.37 + seed*11.1);
        float ang = 6.2831853*r.x;
        float rad = 0.02 + 0.25*r.y * (0.5 + 0.5*C.risk);
        float3 pos = C.center + float3(rad*cos(ang), 0.05*rad*(r.x-0.5), rad*sin(ang));
        float spd = 0.6 + 1.4*r.y + 1.5*C.emit;
        float3 dir = normalize(float3(cos(ang), 0.2*(r.x-0.5), sin(ang)));
        p.pos=pos; p.vel=dir*spd; p.life=1.0; p.seed=seed+1.0; P[gid]=p; return;
    }
    // Mise à jour simple: drag + gravité douce + swirl
    float3 swirl = float3( -p.pos.z, 0.0, p.pos.x) * 0.5;
    float3 acc = -0.15*p.pos + 0.35*swirl;
    p.vel += acc * C.dt;
    p.pos += p.vel * C.dt;
    p.life -= (0.5 + 0.8*C.emit) * C.dt;
    P[gid]=p;
}

struct VOut { float4 position [[position]]; float3 color; };

vertex VOut vtx_main(const device float3 *pos [[buffer(0)]],
                     constant float4x4 &mvp [[buffer(1)]],
                     const device float3 *col [[buffer(2)]],
                     uint vid [[vertex_id]])
{ VOut o; o.position = mvp * float4(pos[vid], 1.0); o.color = col[vid]; return o; }

fragment float4 frag_main(VOut in [[stage_in]]) { return float4(in.color, 1.0); }

struct PVOut { float4 position [[position]]; float ps [[point_size]]; float3 color; };

vertex PVOut vtx_particle(const device Particle *P [[buffer(0)]],
                          constant float4x4 &mvp [[buffer(1)]],
                          constant float &risk [[buffer(2)]],
                          uint vid [[vertex_id]])
{
    Particle p = P[vid]; PVOut o; o.position = mvp * float4(p.pos,1.0);
    float base = 1.5 + 3.0*risk; o.ps = base * clamp(p.life*1.4, 0.2, 1.0);
    float3 hot = float3(1.0, 0.6, 0.2); float3 cool=float3(0.2,0.8,1.0);
    o.color = mix(cool, hot, clamp(risk*0.7 + (1.0-p.life), 0.0, 1.0)); return o;
}

fragment float4 frag_particle(PVOut in [[stage_in]]) { return float4(in.color, 0.9); }

// HUD (quad)
struct HudVOut { float4 position [[position]]; float2 uv; };
vertex HudVOut hud_vtx(const device float4 *vtx [[buffer(0)]], uint vid [[vertex_id]]){
    float4 d=vtx[vid]; HudVOut o; o.position=float4(d.x,d.y,0,1); o.uv=float2(d.z,d.w); return o; }
fragment float4 hud_frag(HudVOut in [[stage_in]], texture2d<float> tex [[texture(0)]], sampler s [[sampler(0)]]){
    return tex.sample(s, in.uv);
}
)MSL";

// ------------------------------- Metrics sampler --------------------------------
struct ProcessInfo { std::string name; int total=0, pub=0, susp=0, risky=0; float ampY=0.35f, freqY=1.0f, zAmp=0.25f, twist=1.0f, hue=0.0f; };
struct GlobalParams { double ampY=0.35, freqY=1.0, zAmp=0.25, twist=1.0, hue=0.0; };
struct GlobalStats  { int total=0, pub=0, susp=0, devices=0, riskyOpen=0; double risk=0.0; };
static inline bool isPrivateIPv4(NSString *ip){ if(!ip) return false; if([ip containsString:@":"]) return false; NSArray *p=[ip componentsSeparatedByString:@"."]; if(p.count!=4) return false; NSInteger a=[p[0] integerValue], b=[p[1] integerValue]; if(a==10) return true; if(a==172 && b>=16 && b<=31) return true; if(a==192 && b==168) return true; return false; }

class MetricsSampler {
public:
    MetricsSampler(): base([[NSProcessInfo processInfo] environment][@"NM_BASE_URL"] ?: @"http://127.0.0.1:8000") {
        period = envf("NM_PERIOD", 0.1);
        sens["ampY"]=envf("NM_SENS_AMPY",35.0); sens["freqY"]=envf("NM_SENS_FREQY",30.0); sens["zAmp"]=envf("NM_SENS_ZAMP",35.0); sens["twist"]=envf("NM_SENS_TWIST",30.0); sens["hue"]=envf("NM_SENS_HUE",25.0);
        smooth = envf("NM_SMOOTH",0.15);
        for (auto k: {"ampY","freqY","zAmp","twist","hue"}) { std::string key = std::string("NM_") + k; double v = envf(key.c_str(), NAN); if(std::isfinite(v)) overrides[k]=v; }
        running = true; worker = std::thread([this]{ loop(); });
        dprint(@"[Metrics] Base URL: %@ | period=%.2fs", base, period);
    }
    ~MetricsSampler(){ running=false; if(worker.joinable()) worker.join(); }

    GlobalParams params() { std::scoped_lock lk(mu); return gp; }
    GlobalStats  stats()  { std::scoped_lock lk(mu); return gs; }
    std::vector<ProcessInfo> topProcesses(size_t k){ std::scoped_lock lk(mu); auto v=procs; std::sort(v.begin(), v.end(),[](const ProcessInfo&a,const ProcessInfo&b){return a.total>b.total;}); if(v.size()>k) v.resize(k); return v; }
    std::vector<std::pair<int,int>> topPorts(size_t k){ std::scoped_lock lk(mu); std::vector<std::pair<int,int>> v(portCounts.begin(), portCounts.end()); std::sort(v.begin(), v.end(),[](const auto&a,const auto&b){return a.second>b.second;}); if(v.size()>k) v.resize(k); return v; }

    void setPaused(bool p){ paused.store(p); }

private:
    NSString *base; double period=0.1; std::atomic<bool> running{false}; std::atomic<bool> paused{false}; std::thread worker; std::mutex mu;
    GlobalParams gp; GlobalStats gs; std::vector<ProcessInfo> procs; std::map<int,int> portCounts; std::map<std::string,double> overrides, sens; double smooth=0.15;

    NSData* fetch(NSString *path){ NSURL *url=[NSURL URLWithString:[base stringByAppendingString:path]]; if(!url) return nil; __block NSData *out=nil; __block BOOL done=false; __block NSError *err=nil; NSURLSessionConfiguration *cfg=[NSURLSessionConfiguration ephemeralSessionConfiguration]; cfg.timeoutIntervalForRequest=1.2; cfg.timeoutIntervalForResource=1.2; NSURLSession *sess=[NSURLSession sessionWithConfiguration:cfg]; NSURLSessionDataTask *task=[sess dataTaskWithURL:url completionHandler:^(NSData *data, NSURLResponse *resp, NSError *error){ out=data; err=error; done=YES; }]; [task resume]; for(int i=0;i<120 && !done;i++){ std::this_thread::sleep_for(std::chrono::milliseconds(10)); } [sess finishTasksAndInvalidate]; if(err && VERBOSE) dprint(@"[HTTP] %@ → FAIL: %@", url.absoluteString, err.localizedDescription); return out; }

    static int toInt(id v){ if([v isKindOfClass:[NSNumber class]]) return [(NSNumber*)v intValue]; if([v isKindOfClass:[NSString class]]) return [(NSString*)v intValue]; return 0; }
    static std::string procName(NSDictionary *p){ NSString *s=(p[@"browser"]?:p[@"process"]?:p[@"app"]?:@"Other"); s=[s stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]]; if(s.length==0) s=@"Other"; return s.UTF8String; }

    void compute(NSDictionary *conns, NSDictionary *devs){
        int total=0, publicC=0, suspC=0; std::map<int,int> ports; std::map<std::string, ProcessInfo> agg; 
        NSArray *features = conns? (conns[@"features"]?:@[]) : @[]; total=(int)features.count;
        for(id f in features){ NSDictionary *p=[f valueForKey:@"properties"]?:@{}; NSString *rip=p[@"remote_ip"]?:@""; int port=toInt(p[@"port"]?:@0); auto name=procName(p); auto &pi=agg[name]; pi.name=name; pi.total++; if(rip.length>0 && !isPrivateIPv4(rip)){ publicC++; pi.pub++; } static const int suspect[] = {23,2323,3389,5900,21,445,135,139,1433,1521}; if(std::find(std::begin(suspect), std::end(suspect), port)!=std::end(suspect)){ suspC++; pi.susp++; } if(port>0) ports[port]++; }
        int devCount=0, riskyOpen=0; std::map<std::string,int> riskyByProc; NSArray *dfeat = devs? (devs[@"features"]?:@[]) : @[]; devCount=(int)dfeat.count;
        for(id d in dfeat){ NSDictionary *p=[d valueForKey:@"properties"]?:@{}; auto name=procName(p); id openPorts=p[@"open_ports"]; std::vector<int> nums; if([openPorts isKindOfClass:[NSString class]]){ NSString *s=(NSString*)openPorts; s=[[s stringByReplacingOccurrencesOfString:@" " withString:@""] copy]; for(NSString *tok in [s componentsSeparatedByString:@","]){ if(tok.length && [[NSCharacterSet decimalDigitCharacterSet] characterIsMember:[tok characterAtIndex:0]]) nums.push_back(tok.intValue); } } else if([openPorts isKindOfClass:[NSArray class]]){ for(id x in (NSArray*)openPorts){ nums.push_back(toInt(x)); } } static const int suspect[] = {23,2323,3389,5900,21,445,135,139,1433,1521}; int cnt=0; for(int v:nums){ if(std::find(std::begin(suspect), std::end(suspect), v)!=std::end(suspect)) cnt++; } riskyOpen+=cnt; riskyByProc[name]+=cnt; }
        auto clamp01=[](double v){ return dclamp(v,0.0,1.0); }; auto norm=[](double v,double ref,double mx){ return dclamp(ref>0? v/ref:0.0, 0.0, mx); };
        double tt=CFAbsoluteTimeGetCurrent(); auto osc=[&](double f,double a=1.0,double p=0.0){ return a*std::sin(tt*f+p); }; auto osc2=[&](double f,double a=1.0,double p=0.0){ return a*std::cos(tt*f*0.7+p); };
        double met_total=norm(total,50,2.0), met_public=norm(publicC,40,2.0), met_susp=norm(suspC,3,1.5), met_dev=norm(devCount,6,1.5), met_risky=norm(riskyOpen,2,1.5);
        double hue=std::fmod(0.3+0.4*std::sin(tt*0.15)+0.3*std::sin(tt*0.25+1.2),1.0);
        double ampY=dclamp(0.2+1.2*met_total+0.15*osc(0.8)+0.1*osc2(0.4),0.15,1.8);
        double freqY=dclamp(0.8+6.0*met_public+0.2*osc(0.6,1.5)+0.15*osc2(0.3),0.5,8.0);
        double zAmp=dclamp(0.05+1.3*met_susp+0.3*osc(2.0,1.2)+0.2*osc2(1.1),0.03,1.6);
        double twist=dclamp(0.3+3.0*met_dev+0.4*osc(1.5,1.5)+0.3*osc2(0.9),0.2,4.0);
        if(overrides.count("ampY")) ampY=overrides["ampY"]; if(overrides.count("freqY")) freqY=overrides["freqY"]; if(overrides.count("zAmp")) zAmp=overrides["zAmp"]; if(overrides.count("twist")) twist=overrides["twist"]; if(overrides.count("hue")) hue=dclamp(overrides["hue"],0.0,1.0);
        ampY=fval(ampY,0.0)*fval(sens["ampY"],1.0)/25.0; zAmp=fval(zAmp,0.0)*fval(sens["zAmp"],1.0)/25.0; twist=fval(twist,0.0)*fval(sens["twist"],1.0)/20.0; freqY=1.0+(fval(freqY,1.0)-1.0)*fval(sens["freqY"],1.0)/20.0; ampY=std::max(0.1,ampY); zAmp=std::max(0.05,zAmp); twist=std::max(0.25,twist); freqY=std::max(0.3,freqY);
        double risk = clamp01( (met_susp*0.4 + met_risky*0.3 + met_public*0.2 + met_total*0.1) + 0.2*osc(0.3) + 0.1*osc2(0.5) );
        std::vector<ProcessInfo> out; out.reserve(agg.size()); for(auto &kv: agg){ auto &pi=kv.second; int t_ = pi.total; int rkp = riskyByProc[kv.first]; pi.ampY = 0.15f + 0.9f*(float)std::min(1.0, (pi.pub/15.0)); pi.freqY= 0.8f + 4.0f*(float)std::min(1.0, (pi.susp/3.0)); pi.zAmp=0.1f+0.8f*(float)std::min(1.0,(rkp/5.0)); pi.twist=0.5f+2.5f*(float)std::min(1.0, ((t_>0)+(rkp>0))*1.0); pi.hue=(float)std::min(1.0, 0.5*(std::min(1.0, pi.susp/2.0)) + 0.4*(std::min(1.0, rkp/4.0)) + 0.1*(t_? (double)pi.pub/t_:0.0)); pi.risky=rkp; out.push_back(pi);}        
        std::scoped_lock lk(mu); gp.ampY=lerp(gp.ampY,ampY,smooth); gp.freqY=lerp(gp.freqY,freqY,smooth); gp.zAmp=lerp(gp.zAmp,zAmp,smooth); gp.twist=lerp(gp.twist,twist,smooth); gp.hue=lerp(gp.hue,hue,smooth); gs={total,publicC,suspC,devCount,riskyOpen,risk}; procs.swap(out); portCounts.swap(ports);
    }

    void loop(){ compute(nil,nil); while(running){ if(!paused.load()) {@autoreleasepool { NSData *c=fetch(@"/connections.json"); NSDictionary *jc=nil; if(c){ jc=[NSJSONSerialization JSONObjectWithData:c options:0 error:nil]; } NSData *d=fetch(@"/devices.json"); NSDictionary *jd=nil; if(d){ jd=[NSJSONSerialization JSONObjectWithData:d options:0 error:nil]; } if(jc||jd) compute(jc,jd);} } std::this_thread::sleep_for(std::chrono::milliseconds((int)std::round(period*1000.0))); } }
};

// ---------------------------------- HUD texture ---------------------------------
@interface HudTexture : NSObject
@property(nonatomic,strong) id<MTLDevice> device; @property(nonatomic,strong) MTKTextureLoader *loader; @property(nonatomic,strong) id<MTLTexture> tex; @property(nonatomic,assign) CGSize sizePx; @property(nonatomic,assign) NSTimeInterval lastBuild; @property(nonatomic,copy) NSString *lastText; @property(nonatomic,assign) int maxW, maxH; - (instancetype)initWithDevice:(id<MTLDevice>)dev; - (void)update:(NSString*)text; @end
@implementation HudTexture
- (instancetype)initWithDevice:(id<MTLDevice>)dev { if((self=[super init])){ _device=dev; _loader=[[MTKTextureLoader alloc] initWithDevice:dev]; _maxW=1024; _maxH=256; _sizePx={0,0}; } return self; }
- (void)update:(NSString*)text { if (self.lastText && [self.lastText isEqualToString:text] && (CFAbsoluteTimeGetCurrent()-self.lastBuild)<0.25) return; NSImage *img=[[NSImage alloc] initWithSize:CGSizeMake(_maxW,_maxH)]; [img lockFocus]; [[NSColor colorWithSRGBRed:0 green:0 blue:0 alpha:0.7] setFill]; NSRectFill(NSMakeRect(0,0,_maxW,_maxH)); NSFont *font=[NSFont monospacedSystemFontOfSize:12 weight:NSFontWeightMedium] ?: [NSFont userFixedPitchFontOfSize:12]; NSMutableParagraphStyle *style=[[NSMutableParagraphStyle alloc] init]; style.lineBreakMode=NSLineBreakByWordWrapping; NSDictionary *attrs=@{ NSFontAttributeName: font, NSForegroundColorAttributeName: [NSColor colorWithSRGBRed:0.9 green:1 blue:0.9 alpha:0.95], NSParagraphStyleAttributeName: style}; [text drawInRect:NSMakeRect(8,_maxH-8-96,_maxW-16,96) withAttributes:attrs]; [img unlockFocus]; NSBitmapImageRep *bmp=[[NSBitmapImageRep alloc] initWithData:[img TIFFRepresentation]]; NSData *png=[bmp representationUsingType:NSBitmapImageFileTypePNG properties:@{}]; if(!png) return; NSError *err=nil; id<MTLTexture> t=[self.loader newTextureWithData:png options:@{MTKTextureLoaderOptionSRGB:@YES} error:&err]; if(err||!t) return; self.tex=t; self.sizePx={ (CGFloat)_maxW, 96 }; self.lastText=text; self.lastBuild=CFAbsoluteTimeGetCurrent(); }
@end

// ---------------------------------- Renderer ------------------------------------
@interface Renderer : NSObject<MTKViewDelegate>
@property(nonatomic,strong) id<MTLDevice> device; @property(nonatomic,strong) id<MTLCommandQueue> queue; @property(nonatomic,strong) MTKView *view;
@property(nonatomic,strong) id<MTLLibrary> lib; @property(nonatomic,strong) id<MTLComputePipelineState> cpsRibbon; @property(nonatomic,strong) id<MTLComputePipelineState> cpsParticles; @property(nonatomic,strong) id<MTLRenderPipelineState> psoRibbons; @property(nonatomic,strong) id<MTLRenderPipelineState> psoParticles; @property(nonatomic,strong) id<MTLRenderPipelineState> psoHUD; @property(nonatomic,strong) id<MTLDepthStencilState> depthState; @property(nonatomic,strong) id<MTLDepthStencilState> depthHUD; @property(nonatomic,strong) id<MTLSamplerState> hudSampler;
@property(nonatomic,strong) NSMutableArray<NSMutableArray<id<MTLBuffer>>*> *ribbonPos; @property(nonatomic,strong) NSMutableArray<NSMutableArray<id<MTLBuffer>>*> *ribbonCol; @property(nonatomic,strong) id<MTLBuffer> hudVB; @property(nonatomic,strong) id<MTLBuffer> axisPos; @property(nonatomic,strong) id<MTLBuffer> axisCol; @property(nonatomic,strong) id<MTLBuffer> particleBuf;
@property(nonatomic,strong) HudTexture *hudtex;
@property(nonatomic,assign) uint32_t N, N2; @property(nonatomic,assign) uint32_t NP; @property(nonatomic,assign) int maxInFlight; @property(nonatomic,assign) NSInteger msaaSamples; @property(nonatomic,assign) BOOL wireframe, showAxes, showHUD, showParticles, pausedAnim, slowmo;
@property(nonatomic,assign) int currentBufferIndex; @property(nonatomic) dispatch_semaphore_t inflight; @property(nonatomic,assign) double t0, lastT, timeScale;
@property(nonatomic,assign) double camTheta, camPhi, camDist; @property(nonatomic,assign) double camThetaV, camPhiV, camDistV; @property(nonatomic,assign) BOOL camAuto; @property(nonatomic,assign) uint64_t frameCounter;
@end

@interface Renderer() { MetricsSampler *metrics; BOOL pauseMetrics; NSPoint lastMouse; BOOL dragL, dragR; }
@end

@implementation Renderer
static const int MAX_RIBBONS = 10;

- (instancetype)initWithView:(MTKView*)v {
    self=[super init]; if(!self) return nil;
    _device=MTLCreateSystemDefaultDevice(); _queue=[_device newCommandQueue]; _view=v; _view.device=_device; _view.colorPixelFormat=MTLPixelFormatBGRA8Unorm_sRGB; _view.depthStencilPixelFormat=MTLPixelFormatDepth32Float;
    _msaaSamples=[self selectSupportedSampleCount:8];
    if(_msaaSamples<8) dprint(@"[MSAA] 8x unsupported, fallback to %ldx", (long)_msaaSamples);
    _view.sampleCount=_msaaSamples;
    _view.paused=NO; _view.enableSetNeedsDisplay=NO; _view.preferredFramesPerSecond=60; _view.clearColor=MTLClearColorMake(0.02,0.02,0.03,1.0); _view.delegate=self; dprint(@"[MTL] Device: %@", _device.name);
    _maxInFlight=3; _inflight=dispatch_semaphore_create(_maxInFlight); _currentBufferIndex=0; _wireframe=NO; _showAxes=YES; _showHUD=YES; _showParticles=YES; _pausedAnim=NO; _slowmo=NO; _timeScale=1.0; pauseMetrics=NO;
    _t0=CFAbsoluteTimeGetCurrent(); _lastT=_t0; _camTheta=0.9; _camPhi=0.7; _camDist=3.2; _camThetaV=_camPhiV=_camDistV=0.0; _camAuto=YES; _frameCounter=0;

    NSError *err=nil;
    _lib=[_device newLibraryWithSource:kMSL options:nil error:&err]; if(err||!_lib) throwMetalFailure(@"library compile", err);
    err=nil;
    _cpsRibbon=[_device newComputePipelineStateWithFunction:[_lib newFunctionWithName:@"make_ribbon"] error:&err]; if(err||!_cpsRibbon) throwMetalFailure(@"ribbon compute pipeline", err);
    err=nil;
    _cpsParticles=[_device newComputePipelineStateWithFunction:[_lib newFunctionWithName:@"update_particles"] error:&err]; if(err||!_cpsParticles) throwMetalFailure(@"particle compute pipeline", err);

    MTLDepthStencilDescriptor *dsd=[[MTLDepthStencilDescriptor alloc] init]; dsd.depthCompareFunction=MTLCompareFunctionLess; dsd.depthWriteEnabled=YES; _depthState=[_device newDepthStencilStateWithDescriptor:dsd];
    MTLDepthStencilDescriptor *dsdHUD=[[MTLDepthStencilDescriptor alloc] init]; dsdHUD.depthCompareFunction=MTLCompareFunctionAlways; dsdHUD.depthWriteEnabled=NO; _depthHUD=[_device newDepthStencilStateWithDescriptor:dsdHUD];

    [self buildPipelines];

    _N=1024; _N2=_N*2; _NP=20000;
    _ribbonPos=[NSMutableArray array]; _ribbonCol=[NSMutableArray array];
    for(int bi=0; bi<_maxInFlight; ++bi){ NSMutableArray *pb=[NSMutableArray array], *cb=[NSMutableArray array]; for(int i=0;i<MAX_RIBBONS;i++){ [pb addObject:[_device newBufferWithLength:_N2*3*4 options:MTLResourceStorageModeShared]]; [cb addObject:[_device newBufferWithLength:_N2*3*4 options:MTLResourceStorageModeShared]]; } [_ribbonPos addObject:pb]; [_ribbonCol addObject:cb]; }
    _particleBuf=[_device newBufferWithLength:sizeof(float)* ( (3+3+1+1) * _NP ) options:MTLResourceStorageModeShared]; // struct Particle en SoA binaire compatible

    float axes[] = {-1.4f,0,0, 1.4f,0,0, 0,-1.2f,0, 0,1.2f,0, 0,0,-1.2f, 0,0,1.2f};
    float cols[] = {1,0,0, 1,0,0, 0,1,0, 0,1,0, 0,0,1, 0,0,1};
    _axisPos=[_device newBufferWithBytes:axes length:sizeof(axes) options:MTLResourceStorageModeShared]; _axisCol=[_device newBufferWithBytes:cols length:sizeof(cols) options:MTLResourceStorageModeShared];
    _hudVB=[_device newBufferWithLength:16*4 options:MTLResourceStorageModeShared]; _hudtex=[[HudTexture alloc] initWithDevice:_device];

    metrics=new MetricsSampler();

    // Key + Mouse
    [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskKeyDown handler:^NSEvent* _Nullable(NSEvent *ev){ return [self handleKey:ev]; }];
    [NSEvent addLocalMonitorForEventsMatchingMask:(NSEventMaskLeftMouseDown|NSEventMaskRightMouseDown|NSEventMaskLeftMouseUp|NSEventMaskRightMouseUp|NSEventMaskLeftMouseDragged|NSEventMaskRightMouseDragged|NSEventMaskScrollWheel) handler:^NSEvent* _Nullable(NSEvent *ev){ [self handleMouse:ev]; return ev; }];
    return self;
}

- (void)buildPipelines {
    NSError *err=nil;
    // Ribbons PSO
    err=nil;
    MTLRenderPipelineDescriptor *rpd=[[MTLRenderPipelineDescriptor alloc] init]; rpd.vertexFunction=[_lib newFunctionWithName:@"vtx_main"]; rpd.fragmentFunction=[_lib newFunctionWithName:@"frag_main"]; rpd.colorAttachments[0].pixelFormat=_view.colorPixelFormat; rpd.depthAttachmentPixelFormat=_view.depthStencilPixelFormat; rpd.rasterSampleCount=_view.sampleCount; _psoRibbons=[_device newRenderPipelineStateWithDescriptor:rpd error:&err]; if(err||!_psoRibbons) throwMetalFailure(@"ribbon render pipeline", err);
    // Particles PSO (additive)
    err=nil;
    MTLRenderPipelineDescriptor *ppd=[[MTLRenderPipelineDescriptor alloc] init]; ppd.vertexFunction=[_lib newFunctionWithName:@"vtx_particle"]; ppd.fragmentFunction=[_lib newFunctionWithName:@"frag_particle"]; ppd.colorAttachments[0].pixelFormat=_view.colorPixelFormat; ppd.depthAttachmentPixelFormat=_view.depthStencilPixelFormat; ppd.rasterSampleCount=_view.sampleCount; ppd.colorAttachments[0].blendingEnabled=YES; ppd.colorAttachments[0].sourceRGBBlendFactor=MTLBlendFactorOne; ppd.colorAttachments[0].destinationRGBBlendFactor=MTLBlendFactorOne; ppd.colorAttachments[0].rgbBlendOperation=MTLBlendOperationAdd; _psoParticles=[_device newRenderPipelineStateWithDescriptor:ppd error:&err]; if(err||!_psoParticles) throwMetalFailure(@"particle render pipeline", err);
    // HUD PSO
    err=nil;
    MTLRenderPipelineDescriptor *hud=[[MTLRenderPipelineDescriptor alloc] init]; hud.vertexFunction=[_lib newFunctionWithName:@"hud_vtx"]; hud.fragmentFunction=[_lib newFunctionWithName:@"hud_frag"]; hud.colorAttachments[0].pixelFormat=_view.colorPixelFormat; hud.depthAttachmentPixelFormat=_view.depthStencilPixelFormat; hud.rasterSampleCount=_view.sampleCount; hud.colorAttachments[0].blendingEnabled=YES; hud.colorAttachments[0].sourceRGBBlendFactor=MTLBlendFactorSourceAlpha; hud.colorAttachments[0].destinationRGBBlendFactor=MTLBlendFactorOneMinusSourceAlpha; _psoHUD=[_device newRenderPipelineStateWithDescriptor:hud error:&err]; if(err||!_psoHUD) throwMetalFailure(@"HUD render pipeline", err);
    MTLSamplerDescriptor *sd=[[MTLSamplerDescriptor alloc] init]; sd.minFilter=MTLSamplerMinMagFilterLinear; sd.magFilter=MTLSamplerMinMagFilterLinear; sd.sAddressMode=MTLSamplerAddressModeClampToEdge; sd.tAddressMode=MTLSamplerAddressModeClampToEdge; _hudSampler=[_device newSamplerStateWithDescriptor:sd];
}

- (NSEvent*)handleKey:(NSEvent*)ev {
    NSString *ch=ev.charactersIgnoringModifiers.lowercaseString ?: @""; unsigned short kc=ev.keyCode; auto stopAuto=^{ self.camAuto=NO; };
    if([ch isEqualToString:@"a"]) { self.showAxes=!self.showAxes; return nil; }
    if([ch isEqualToString:@"h"]) { self.showHUD=!self.showHUD; return nil; }
    if([ch isEqualToString:@"p"]) { self.showParticles=!self.showParticles; return nil; }
    if([ch isEqualToString:@"k"]) { pauseMetrics=!pauseMetrics; metrics->setPaused(pauseMetrics); return nil; }
    if([ch isEqualToString:@" "]) { self.pausedAnim=!self.pausedAnim; return nil; }
    if([ch isEqualToString:@"o"]) { self.slowmo=!self.slowmo; self.timeScale = self.slowmo?0.25:1.0; return nil; }
    if([ch isEqualToString:@"r"]) { self.camTheta=0.9; self.camPhi=0.7; self.camDist=3.2; self.camThetaV=self.camPhiV=self.camDistV=0; self.camAuto=YES; return nil; }
    if([ch isEqualToString:@"f"]) { self.wireframe=!self.wireframe; return nil; }
    if([ch isEqualToString:@"m"]) { NSInteger n=[self nextSupportedSampleCountAfter:self.msaaSamples]; [self setMSAASamples:n]; return nil; }
    if([ch isEqualToString:@"8"]) { [self setMSAASamples:8]; return nil; }
    if([ch isEqualToString:@"4"]) { [self setMSAASamples:4]; return nil; }
    if([ch isEqualToString:@"1"]) { [self setMSAASamples:1]; return nil; }
    if([ch isEqualToString:@"+"]||[ch isEqualToString:@"="]||[ch isEqualToString:@"w"]||[ch isEqualToString:@"z"]) { stopAuto(); self.camDist=std::max(0.6, self.camDist-0.12); return nil; }
    if([ch isEqualToString:@"-"]||[ch isEqualToString:@"_"]||[ch isEqualToString:@"s"]) { stopAuto(); self.camDist=std::min(10.0, self.camDist+0.12); return nil; }
    if([ch isEqualToString:@"q"]||kc==123) { stopAuto(); self.camTheta -= 0.06; return nil; }
    if([ch isEqualToString:@"d"]||kc==124) { stopAuto(); self.camTheta += 0.06; return nil; }
    if(kc==126) { stopAuto(); self.camPhi = fclamp(self.camPhi + 0.05, -1.2, 1.2); return nil; }
    if(kc==125) { stopAuto(); self.camPhi = fclamp(self.camPhi - 0.05, -1.2, 1.2); return nil; }
    return ev;
}

- (void)handleMouse:(NSEvent*)ev {
    NSPoint p = [ev locationInWindow]; if(ev.type==NSEventTypeLeftMouseDown){ dragL=YES; lastMouse=p; self.camAuto=NO; }
    else if(ev.type==NSEventTypeRightMouseDown){ dragR=YES; lastMouse=p; self.camAuto=NO; }
    else if(ev.type==NSEventTypeLeftMouseUp){ dragL=NO; }
    else if(ev.type==NSEventTypeRightMouseUp){ dragR=NO; }
    else if(ev.type==NSEventTypeLeftMouseDragged){ NSPoint d={p.x-lastMouse.x,p.y-lastMouse.y}; lastMouse=p; self.camTheta += d.x*0.003; self.camPhi = fclamp(self.camPhi + d.y*0.003, -1.2, 1.2); }
    else if(ev.type==NSEventTypeRightMouseDragged){ NSPoint d={p.x-lastMouse.x,p.y-lastMouse.y}; lastMouse=p; self.camDist = fclamp(self.camDist + d.y*0.01, 0.6, 10.0); }
    else if(ev.type==NSEventTypeScrollWheel){ self.camDist = fclamp(self.camDist + ev.scrollingDeltaY*0.01, 0.6, 10.0); }
}

- (NSInteger)selectSupportedSampleCount:(NSInteger)desired {
    desired=std::max<NSInteger>(1,std::min<NSInteger>(8, desired));
    if(![_device respondsToSelector:@selector(supportsTextureSampleCount:)]) return desired>1?1:desired;
    NSInteger candidates[] = {8,4,2,1};
    size_t count = sizeof(candidates)/sizeof(candidates[0]);
    for(size_t i=0;i<count;i++){
        NSInteger c=candidates[i];
        if(c>desired) continue;
        if([_device supportsTextureSampleCount:(NSUInteger)c]) return c;
    }
    for(size_t i=0;i<count;i++){
        NSInteger c=candidates[i];
        if([_device supportsTextureSampleCount:(NSUInteger)c]) return c;
    }
    return 1;
}

- (NSInteger)nextSupportedSampleCountAfter:(NSInteger)current {
    NSInteger candidates[] = {1,2,4,8};
    NSInteger supported[4]; size_t count=0;
    BOOL canQuery=[_device respondsToSelector:@selector(supportsTextureSampleCount:)];
    for(size_t i=0;i<4;i++){
        NSInteger c=candidates[i];
        BOOL ok = (c==1) ? YES : (canQuery && [_device supportsTextureSampleCount:(NSUInteger)c]);
        if(ok) supported[count++]=c;
    }
    if(count==0){
        supported[count++]=1;
    }
    size_t idx=0;
    for(; idx<count; ++idx){
        if(supported[idx]==current) break;
    }
    if(idx==count) return supported[0];
    size_t next=(idx+1)%count;
    return supported[next];
}

- (void)setMSAASamples:(NSInteger)samples {
    samples=std::max<NSInteger>(1,std::min<NSInteger>(8,samples));
    NSInteger actual=[self selectSupportedSampleCount:samples];
    if(actual!=samples) dprint(@"[MSAA] %ldx unsupported, fallback to %ldx", (long)samples, (long)actual);
    if(actual==_msaaSamples) return;
    _msaaSamples=actual;
    _view.sampleCount=_msaaSamples;
    [self buildPipelines];
    dprint(@"[MSAA] %ldx", (long)_msaaSamples);
}

// Matrices utilitaires
static void mat4Mul(const float a[16], const float b[16], float r[16]){ for(int row=0;row<4;row++) for(int col=0;col<4;col++) r[col+row*4]= a[row*4+0]*b[col+0] + a[row*4+1]*b[col+4] + a[row*4+2]*b[col+8] + a[row*4+3]*b[col+12]; }
static void mat4Perspective(float fovyRad,float aspect,float zn,float zf,float m[16]){ float f=1.0f/std::tan(fovyRad*0.5f); for(int i=0;i<16;i++) m[i]=0; m[0]=f/aspect; m[5]=f; m[10]=(zf+zn)/(zn-zf); m[11]=-1; m[14]=(2*zf*zn)/(zn-zf); }
static void mat4LookAt(const float eye[3],const float center[3],const float upv[3], float m[16]){ float fx=center[0]-eye[0], fy=center[1]-eye[1], fz=center[2]-eye[2]; float rl=1.0f/std::sqrt(fx*fx+fy*fy+fz*fz); fx*=rl; fy*=rl; fz*=rl; float sx=fy*upv[2]-fz*upv[1], sy=fz*upv[0]-fx*upv[2], sz=fx*upv[1]-fy*upv[0]; rl=1.0f/std::sqrt(sx*sx+sy*sy+sz*sz); sx*=rl; sy*=rl; sz*=rl; float ux=sy*fz - sz*fy, uy=sz*fx - sx*fz, uz=sx*fy - sy*fx; float v[16]={ sx,ux,-fx,0,  sy,uy,-fy,0,  sz,uz,-fz,0,  0,0,0,1 }; for(int i=0;i<16;i++) m[i]=v[i]; }

- (NSString*)hudString {
    GlobalParams pg=metrics->params(); GlobalStats sg=metrics->stats(); auto ports=metrics->topPorts(6); auto procs=metrics->topProcesses(2);
    std::ostringstream pstr; for(size_t i=0;i<ports.size();++i){ if(i) pstr<<", "; pstr<<ports[i].first<<":"<<ports[i].second; }
    std::ostringstream pr; for(size_t i=0;i<procs.size();++i){ if(i) pr<<" | "; pr<<procs[i].name<<"(T="<<procs[i].total<<",S="<<procs[i].susp<<")"; }
    std::ostringstream ss; ss.setf(std::ios::fixed); ss<<std::setprecision(2);
    ss<<"Conns: "<<sg.total<<"  Public: "<<sg.pub<<"  Susp: "<<sg.susp<<"  Risk: "<<sg.risk<<"\n";
    ss<<"Params: A="<<pg.ampY<<" F="<<pg.freqY<<" Z="<<pg.zAmp<<" T="<<pg.twist<<"\n";
    ss<<"Ports: "<<(ports.empty()?"—":pstr.str())<<"\n";
    ss<<"Processes: "<<(procs.empty()?"—":pr.str());
    return [NSString stringWithUTF8String:ss.str().c_str()];
}

- (BOOL)updateHUDQuad {
    if(!_showHUD) return NO; NSString *txt=[self hudString]; [_hudtex update:txt]; if(!_hudtex.tex) return NO; float vw=_view.drawableSize.width, vh=_view.drawableSize.height; float ox=12, oy=12; float tw=_hudtex.sizePx.width, th=_hudtex.sizePx.height; float x0=-1.0f + 2.0f*(ox/std::max(1.0f,vw)); float y0= 1.0f - 2.0f*(oy/std::max(1.0f,vh)); float x1=-1.0f + 2.0f*((ox+tw)/std::max(1.0f,vw)); float y1= 1.0f - 2.0f*((oy+th)/std::max(1.0f,vh)); float vMax = th / 256.0f; float verts[16]={ x0,y0,0.0f,vMax, x1,y0,1.0f,vMax, x0,y1,0.0f,0.0f, x1,y1,1.0f,0.0f }; memcpy(_hudVB.contents, verts, sizeof(verts)); return YES; }

- (void)mtkView:(MTKView *)view drawableSizeWillChange:(CGSize)size { dprint(@"[View] %.0fx%.0f", size.width, size.height); }

- (void)drawInMTKView:(MTKView *)view {
    dispatch_semaphore_wait(_inflight, DISPATCH_TIME_FOREVER);
    @autoreleasepool {
        double now=CFAbsoluteTimeGetCurrent(); double rawdt=now-_lastT; _lastT=now; if(_pausedAnim) rawdt=0.0; double dt=rawdt*_timeScale; if(_slowmo) dt*=0.25; double t=now-_t0;
        GlobalParams Pg=metrics->params(); GlobalStats Sg=metrics->stats();
        // Camera spring vers une trajectoire orbitale animée par le risque
        double targetTheta = _camAuto? (0.6 + 0.35*sin(t*0.25) + 0.2*Sg.risk*sin(t*0.9)) : _camTheta;
        double targetPhi   = _camAuto? (0.5 + 0.15*cos(t*0.37) + 0.1*Sg.risk*cos(t*0.6)) : _camPhi;
        double targetDist  = _camAuto? (3.2 + 0.4*sin(t*0.17) + 0.4*Sg.risk) : _camDist;
        auto spring=[&](double &x,double &v,double tgt){ double k=8.0, c=1.8; double a=k*(tgt-x)-c*v; v+=a*dt; x+=v*dt; };
        spring(_camTheta,_camThetaV,targetTheta); spring(_camPhi,_camPhiV,targetPhi); spring(_camDist,_camDistV,targetDist);

        uint64_t frameIndex = _frameCounter++;

        // --- Compute ribbons (MAX_RIBBONS) ---
        id<MTLCommandBuffer> cmd=[_queue commandBuffer]; _currentBufferIndex=(_currentBufferIndex+1)%_maxInFlight; auto currentPos=_ribbonPos[_currentBufferIndex]; auto currentCol=_ribbonCol[_currentBufferIndex];
        uint32_t N=_N; id<MTLBuffer> nbuf=[_device newBufferWithBytes:&N length:4 options:MTLResourceStorageModeShared]; float tf=(float)t; id<MTLBuffer> tbuf=[_device newBufferWithBytes:&tf length:4 options:MTLResourceStorageModeShared];
        float span=1.8f; float step=span/(MAX_RIBBONS-1);
        float baseThick=0.03f; int used=MAX_RIBBONS;
        auto top=metrics->topProcesses(used);
        std::vector<int> indices(MAX_RIBBONS); std::iota(indices.begin(), indices.end(), 0);
        std::rotate(indices.begin(), indices.begin()+((int)(frameIndex%MAX_RIBBONS)), indices.end());
        for(int it=0; it<used; ++it){
            int i=indices[it];
            float baseY = -span*0.5f + step*i;
            int metricIndex = it < (int)top.size() ? it : (int)(i%std::max<size_t>(1, top.size()));
            float ampY, freqY, zAmp, twist, hue;
            if(metricIndex<(int)top.size()){
                auto &d=top[metricIndex];
                ampY=d.ampY; freqY=d.freqY; zAmp=d.zAmp; twist=d.twist; hue=d.hue;
            } else {
                ampY=Pg.ampY; freqY=Pg.freqY; zAmp=Pg.zAmp; twist=Pg.twist; hue=Pg.hue;
            }
            float thick = std::max(0.016f, baseThick*(0.7f+0.8f*hue)) * (1.0f + 0.3f*sin(1.7f*t + i));
            float pulse = (float)(0.3 + 0.7*Sg.risk);
            float noise = (float)fmod((i*0.173 + 0.37*t), 1000.0);
            float params[10] = {ampY,freqY,zAmp,twist,hue,thick,baseY,(float)t,pulse,noise};
            id<MTLBuffer> pbuf=[_device newBufferWithBytes:params length:sizeof(params) options:MTLResourceStorageModeShared];
            id<MTLComputeCommandEncoder> ce=[cmd computeCommandEncoder]; [ce setComputePipelineState:_cpsRibbon]; [ce setBuffer:currentPos[i] offset:0 atIndex:0]; [ce setBuffer:nbuf offset:0 atIndex:1]; [ce setBuffer:tbuf offset:0 atIndex:2]; [ce setBuffer:currentCol[i] offset:0 atIndex:3]; [ce setBuffer:pbuf offset:0 atIndex:4]; NSUInteger tg=128, groups=(N+tg-1)/tg; [ce dispatchThreadgroups:MTLSizeMake(groups,1,1) threadsPerThreadgroup:MTLSizeMake(tg,1,1)]; [ce endEncoding];
        }

        // --- Compute particles ---
        if(_showParticles){ struct { float dt; float t; float emit; float center[3]; float risk; } ctrl = { (float)dt, (float)t, (float)(0.2+0.8*Sg.risk), {0,0,0}, (float)Sg.risk}; id<MTLBuffer> cbuf=[_device newBufferWithBytes:&ctrl length:sizeof(ctrl) options:MTLResourceStorageModeShared]; id<MTLBuffer> pN=[_device newBufferWithBytes:&_NP length:4 options:MTLResourceStorageModeShared]; id<MTLComputeCommandEncoder> ce=[cmd computeCommandEncoder]; [ce setComputePipelineState:_cpsParticles]; [ce setBuffer:_particleBuf offset:0 atIndex:0]; [ce setBuffer:pN offset:0 atIndex:1]; [ce setBuffer:cbuf offset:0 atIndex:2]; NSUInteger tg=256, groups=(_NP+tg-1)/tg; [ce dispatchThreadgroups:MTLSizeMake(groups,1,1) threadsPerThreadgroup:MTLSizeMake(tg,1,1)]; [ce endEncoding]; }

        // --- Render ---
        MTLRenderPassDescriptor *rpd=view.currentRenderPassDescriptor; if(!rpd){ [cmd addCompletedHandler:^(__unused id<MTLCommandBuffer> _Nonnull){ dispatch_semaphore_signal(self->_inflight);}]; [cmd commit]; return; }
        id<MTLRenderCommandEncoder> enc=[cmd renderCommandEncoderWithDescriptor:rpd]; [enc setDepthStencilState:_depthState]; [enc setTriangleFillMode:(_wireframe?MTLTriangleFillModeLines:MTLTriangleFillModeFill)];

        float w=view.drawableSize.width, h=view.drawableSize.height, aspect=w/std::max(1.f,h); float eye[3],ctr[3]={0,0,0},upv[3]={0,1,0}; eye[0]=_camDist*std::sin(_camTheta)*std::cos(_camPhi); eye[1]=_camDist*std::sin(_camPhi); eye[2]=_camDist*std::cos(_camTheta)*std::cos(_camPhi); float V[16],P[16],MVP[16]; mat4LookAt(eye,ctr,upv,V); mat4Perspective((float)M_PI/180.f*55.f, aspect, 0.1f, 100.0f, P); mat4Mul(P,V,MVP); id<MTLBuffer> mvp=[_device newBufferWithBytes:MVP length:sizeof(MVP) options:MTLResourceStorageModeShared];

        [enc setRenderPipelineState:_psoRibbons]; for(int i=0;i<used;i++){ [enc setVertexBuffer:currentPos[i] offset:0 atIndex:0]; [enc setVertexBuffer:mvp offset:0 atIndex:1]; [enc setVertexBuffer:currentCol[i] offset:0 atIndex:2]; [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:_N2]; }
        if(_showAxes){ [enc setVertexBuffer:_axisPos offset:0 atIndex:0]; [enc setVertexBuffer:mvp offset:0 atIndex:1]; [enc setVertexBuffer:_axisCol offset:0 atIndex:2]; [enc drawPrimitives:MTLPrimitiveTypeLine vertexStart:0 vertexCount:6]; }

        if(_showParticles){ [enc setRenderPipelineState:_psoParticles]; [enc setVertexBuffer:_particleBuf offset:0 atIndex:0]; [enc setVertexBuffer:mvp offset:0 atIndex:1]; float risk=(float)Sg.risk; id<MTLBuffer> rb=[_device newBufferWithBytes:&risk length:4 options:MTLResourceStorageModeShared]; [enc setVertexBuffer:rb offset:0 atIndex:2]; [enc drawPrimitives:MTLPrimitiveTypePoint vertexStart:0 vertexCount:_NP]; }

        if([self updateHUDQuad]){ [enc setDepthStencilState:_depthHUD]; [enc setRenderPipelineState:_psoHUD]; [enc setVertexBuffer:_hudVB offset:0 atIndex:0]; [enc setFragmentTexture:_hudtex.tex atIndex:0]; [enc setFragmentSamplerState:_hudSampler atIndex:0]; [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4]; }
        [enc endEncoding]; [cmd addCompletedHandler:^(__unused id<MTLCommandBuffer> _Nonnull){ dispatch_semaphore_signal(self->_inflight);}]; if(view.currentDrawable) [cmd presentDrawable:view.currentDrawable]; [cmd commit];
    }
}
@end

// ----------------------------------- App ----------------------------------------
int main(int argc, const char * argv[]) {
    @autoreleasepool {
        [NSApplication sharedApplication]; NSRect winRect=NSMakeRect(100,100,1200,800);
        NSWindow *win=[[NSWindow alloc] initWithContentRect:winRect styleMask:(NSWindowStyleMaskTitled|NSWindowStyleMaskClosable|NSWindowStyleMaskResizable) backing:NSBackingStoreBuffered defer:NO];
        [win setTitle:@"3D Network Ribbons — Hyper Anim (C++)"]; MTKView *view=[[MTKView alloc] initWithFrame:win.contentView.bounds device:MTLCreateSystemDefaultDevice()]; view.autoresizingMask=NSViewWidthSizable|NSViewHeightSizable; [win setContentView:view]; [win makeKeyAndOrderFront:nil]; [NSApp activateIgnoringOtherApps:YES];
        (void)[[Renderer alloc] initWithView:view];
        [NSApp run];
    }
    return 0;
}
