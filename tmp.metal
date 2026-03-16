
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
