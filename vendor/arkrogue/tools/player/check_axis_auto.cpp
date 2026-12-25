#include "../../src/arkrogue/player/native/axis_auto_contract.h"

#include <array>
#include <cassert>
#include <limits>

int main() {
    using ark::AxisNativeAutoGuard;
    using ark::AxisNativeAutoObservation;
    using ark::AxisNativeAutoSchema;
    using ark::CheckAxisNativeAutoIdentity;
    using ark::CheckAxisNativeAutoTiming;

    assert(CheckAxisNativeAutoIdentity(AxisNativeAutoSchema, "manifest-a", "manifest-a", -7, -7).empty());
    assert(CheckAxisNativeAutoIdentity("unknown", "manifest-a", "manifest-a", -7, -7) ==
        "native_auto_payload_schema");
    assert(CheckAxisNativeAutoIdentity(AxisNativeAutoSchema, "manifest-a", "manifest-b", -7, -7) ==
        "native_auto_manifest_mismatch");
    assert(CheckAxisNativeAutoIdentity(AxisNativeAutoSchema, "manifest-a", "manifest-a", -7, 7) ==
        "native_auto_seed_mismatch");

    // Deliberately equal observations; acceptance preserves representable input
    // only and cannot assert simultaneous engine consumption.
    const std::array times{0.0, 0.125, 0.125, 7.5};
    assert(CheckAxisNativeAutoTiming(times, times.size(), 9.0).empty());
    assert(CheckAxisNativeAutoTiming(times, 3, 9.0) == "native_auto_timestamp_count");
    assert(CheckAxisNativeAutoTiming({}, 0, 0.0) == "native_auto_timestamp_count");
    assert(CheckAxisNativeAutoTiming(times, times.size(), -1.0) == "native_auto_metadata_time");
    assert(CheckAxisNativeAutoTiming(times, times.size(), 7.5).empty());
    assert(CheckAxisNativeAutoTiming(times, times.size(), 7.0) == "native_auto_timestamp_beyond_reference");
    const std::array descending{0.2, 0.1};
    assert(CheckAxisNativeAutoTiming(descending, 2, 9.0) == "native_auto_timestamp_order");
    const std::array invalid{std::numeric_limits<double>::quiet_NaN()};
    assert(CheckAxisNativeAutoTiming(invalid, 1, 9.0) == "native_auto_invalid_timestamp");
    const std::array overflow{std::numeric_limits<double>::max()};
    assert(CheckAxisNativeAutoTiming(overflow, 1, 9.0) == "native_auto_invalid_timestamp");

    AxisNativeAutoGuard proxy;
    assert(proxy.Observe(false, false) == AxisNativeAutoObservation::waiting);
    assert(!proxy.SawOnlyProxyWhenPlaying());
    assert(proxy.Observe(true, true) == AxisNativeAutoObservation::active);
    assert(proxy.SawOnlyProxyWhenPlaying());
    assert(proxy.Observe(true, false, true) == AxisNativeAutoObservation::waiting);
    assert(proxy.SawOnlyProxyWhenPlaying());
    assert(proxy.Observe(true, false) == AxisNativeAutoObservation::interrupted);
    assert(proxy.Observe(true, true) == AxisNativeAutoObservation::interrupted);
    assert(proxy.Observe(true, false, true) == AxisNativeAutoObservation::interrupted);
    assert(!proxy.SawOnlyProxyWhenPlaying());

    AxisNativeAutoGuard unobserved_finish;
    assert(unobserved_finish.Observe(true, false, true) == AxisNativeAutoObservation::waiting);
    assert(!unobserved_finish.SawOnlyProxyWhenPlaying());

    AxisNativeAutoGuard missing_proxy;
    assert(missing_proxy.Observe(true, false) == AxisNativeAutoObservation::interrupted);
    assert(!missing_proxy.SawOnlyProxyWhenPlaying());
}
