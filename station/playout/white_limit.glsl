// UHF 13 white limit: keeps the brightest parts of the picture below full white.
//
// On an RF (coax) hookup, picture that hits full white can leak into the sound as a raspy buzz.
// Below the knee nothing changes; above it, highlights roll off smoothly toward `white` instead of
// clipping, so detail in bright skies and title cards survives.
// mpv's `gpu` output can't take shader parameters, so the station writes a copy of this file with
// WHITE_LEVEL replaced by the setting (0.5 to 1.0) and loads that.

//!HOOK OUTPUT
//!BIND HOOKED
//!DESC UHF 13 white limit

vec4 hook() {
    vec4 color = HOOKED_texOff(0);
    float white = WHITE_LEVEL;
    float knee = 2.0 * white - 1.0;          // white 0.90 -> roll-off starts at 0.80
    float peak = max(max(color.r, color.g), color.b);
    if (peak <= knee)
        return color;
    float room = white - knee;
    float limited = knee + room * (1.0 - exp(-(peak - knee) / room));   // slope 1 at the knee, never reaches white
    color.rgb *= limited / peak;               // scale all three channels: same hue, just less bright
    return color;
}
