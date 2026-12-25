#pragma once

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <span>
#include <string_view>

namespace ark {

inline constexpr std::string_view AxisNativeAutoSchema = "arkrogue-native-auto-v1";

inline std::string_view CheckAxisNativeAutoIdentity(std::string_view schema,
        std::string_view source_manifest, std::string_view expected_manifest,
        std::int32_t seed, std::int32_t expected_seed) noexcept {
    if (schema != AxisNativeAutoSchema) return "native_auto_payload_schema";
    if (source_manifest.empty() || source_manifest != expected_manifest) {
        return "native_auto_manifest_mismatch";
    }
    if (seed != expected_seed) return "native_auto_seed_mismatch";
    return {};
}

// Validate the engine's timestamp representation, not an assumed frame-to-time
// conversion. Equal values preserve input order in the journal; they do not
// prove that the engine consumes more than one action on the same logic frame.
inline std::string_view CheckAxisNativeAutoTiming(std::span<const double> timestamps,
        std::size_t actions, double reference_play_time) {
    const auto valid_time = [](double value) {
        return std::isfinite(value) && value >= 0.0 &&
            value <= (std::numeric_limits<float>::max)();
    };
    if (actions == 0 || actions > 16384 || timestamps.size() != actions) {
        return "native_auto_timestamp_count";
    }
    if (!valid_time(reference_play_time)) return "native_auto_metadata_time";
    double previous = 0.0;
    for (const auto value : timestamps) {
        if (!valid_time(value)) return "native_auto_invalid_timestamp";
        if (value < previous) return "native_auto_timestamp_order";
        // This adapter only accepts the supplied reference's numeric span. It
        // does not claim the engine cannot address anything beyond the span.
        if (value > reference_play_time) return "native_auto_timestamp_beyond_reference";
        previous = value;
    }
    return {};
}

// The opening UI may run before the engine starts playing. Once it starts,
// do not let an absent or subsequently cancelled proxy execute as hand input.
enum class AxisNativeAutoObservation { waiting, active, interrupted };

struct AxisNativeAutoGuard {
    bool saw_active = false;
    bool interrupted = false;

    AxisNativeAutoObservation Observe(bool playing, bool auto_active,
                                     bool natural_terminal = false) noexcept {
        if (interrupted) return AxisNativeAutoObservation::interrupted;
        if (!playing || natural_terminal) return AxisNativeAutoObservation::waiting;
        if (!auto_active) {
            interrupted = true;
            return AxisNativeAutoObservation::interrupted;
        }
        saw_active = true;
        return AxisNativeAutoObservation::active;
    }

    bool SawOnlyProxyWhenPlaying() const noexcept { return saw_active && !interrupted; }
};

}  // namespace ark
