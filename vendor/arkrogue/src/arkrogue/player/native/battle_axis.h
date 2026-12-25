#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <set>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace ark {

enum class AxisExecutor { NativeAuto, NativeManual };
enum class AxisPhase { Queue, PausedUi };

inline constexpr std::size_t AxisActionLimit = 512;

struct AxisAction {
    std::string action_id;
    std::uint32_t frame = 0;
    AxisPhase phase = AxisPhase::Queue;
    std::uint32_t seq = 0;
    std::size_t slot = 0;
    std::int32_t x = 0;
    std::int32_t y = 0;
    std::string direction;
};

struct AxisSessionContext {
    AxisExecutor executor = AxisExecutor::NativeManual;
    std::string attempt_id;
    std::string axis_sha256;
    std::string input_sha256;
    std::vector<AxisAction> actions;
    std::string auto_native_payload;
};

inline std::string_view AxisExecutorName(AxisExecutor executor) noexcept {
    return executor == AxisExecutor::NativeAuto ? "native-auto" : "native-manual";
}

inline bool AxisAttemptIdValid(std::string_view id) {
    return id.size() == 32 && std::all_of(id.begin(), id.end(), [](char c) {
        return ('0' <= c && c <= '9') || ('a' <= c && c <= 'f');
    });
}

inline void CheckAxisActions(std::span<const AxisAction> actions, std::size_t operator_count) {
    if (actions.empty() || actions.size() > AxisActionLimit) {
        throw std::runtime_error("Axis action count is out of range");
    }
    std::set<std::string_view> ids;
    const AxisAction* previous = nullptr;
    for (const auto& action : actions) {
        if (action.action_id.empty() || action.action_id.size() > 64 ||
                !std::all_of(action.action_id.begin(), action.action_id.end(), [](char c) {
                    return ('A' <= c && c <= 'Z') || ('a' <= c && c <= 'z') ||
                        ('0' <= c && c <= '9') || c == '_' || c == '-';
                }) || !ids.insert(action.action_id).second) {
            throw std::runtime_error("Invalid or duplicate axis action_id");
        }
        if (action.seq >= AxisActionLimit || action.slot >= operator_count || action.x < 0 || action.y < 0) {
            throw std::runtime_error("Axis deployment references an invalid sequence, slot or position");
        }
        if (action.direction != "up" && action.direction != "down" &&
                action.direction != "left" && action.direction != "right") {
            throw std::runtime_error("Invalid axis deployment direction");
        }
        if (previous && (action.frame < previous->frame ||
                (action.frame == previous->frame &&
                 (action.phase != previous->phase || action.seq <= previous->seq)))) {
            throw std::runtime_error("Axis actions are not in strict frame/phase/sequence order");
        }
        previous = &action;
    }
}

// These capabilities belong to the verified Player adapter, never to a user file.
struct ManualAxisCapabilities {
    bool queue = false;
    bool same_frame_queue = false;
    bool paused_ui = false;
};

inline std::string_view ManualAxisUnsupported(std::span<const AxisAction> actions,
                                              ManualAxisCapabilities caps = {}) noexcept {
    const AxisAction* previous = nullptr;
    for (const auto& action : actions) {
        if (action.phase == AxisPhase::PausedUi && !caps.paused_ui) return "manual_paused_ui_uncalibrated";
        if (action.phase == AxisPhase::Queue && !caps.queue) return "manual_queue_frame_uncalibrated";
        if (action.phase == AxisPhase::Queue && previous && previous->frame == action.frame &&
                !caps.same_frame_queue) return "manual_same_frame_queue_uncalibrated";
        previous = &action;
    }
    return {};
}

struct AxisFrameObservation {
    std::uint64_t session = 0;
    std::uint32_t frame = 0;
    bool paused = false;
    bool native_queue_empty = false;
};

enum class AxisCursorState { BeforeFrame, Ready, AwaitEvidence, Complete, Rejected, WrongSession };

// No wall clock, fake ticks, rollback, or game objects. This cursor advances only with
// explicit evidence supplied by a calibrated, session-bound local Player adapter.
class ManualAxisCursor {
public:
    ManualAxisCursor(std::uint64_t session, std::span<const AxisAction> actions,
                     ManualAxisCapabilities capabilities)
        : session_(session), actions_(actions), error_(ManualAxisUnsupported(actions, capabilities)) {}

    AxisCursorState Observe(AxisFrameObservation observation) {
        if (observation.session != session_) return AxisCursorState::WrongSession;
        if (!error_.empty()) return AxisCursorState::Rejected;
        if (position_ == actions_.size()) return AxisCursorState::Complete;
        const auto& current = actions_[position_];
        if (observation.frame > current.frame) return Reject(accepted_ ? "action_effect_unconfirmed" : "missed_frame");
        if (observation.frame < current.frame) {
            return accepted_ ? Reject("logic_frame_regressed") : AxisCursorState::BeforeFrame;
        }
        if (current.phase == AxisPhase::PausedUi && !observation.paused) return Reject("manual_pause_lost");
        if (accepted_) return AxisCursorState::AwaitEvidence;
        if (!observation.native_queue_empty) return Reject("pending_operation_exists");
        return AxisCursorState::Ready;
    }

    bool Accept(AxisFrameObservation observation) {
        if (Observe(observation) != AxisCursorState::Ready) return false;
        accepted_ = true;
        return true;
    }

    bool Confirm(std::uint64_t session, std::string_view id,
                 std::optional<std::uint32_t> consumed_frame,
                 std::optional<std::uint32_t> effect_frame) {
        if (session != session_ || !error_.empty() || !accepted_ || position_ == actions_.size()) return false;
        const auto& current = actions_[position_];
        if (id != current.action_id || !consumed_frame || !effect_frame) return false;
        if (*consumed_frame != current.frame || *effect_frame != current.frame) {
            Reject("action_frame_mismatch");
            return false;
        }
        ++position_;
        accepted_ = false;
        return true;
    }

    AxisCursorState Reject(std::string_view reason) {
        if (error_.empty()) error_ = reason;
        return AxisCursorState::Rejected;
    }

    const AxisAction* NextAction() const noexcept {
        return position_ < actions_.size() ? &actions_[position_] : nullptr;
    }

    std::size_t VerifiedPrefix() const noexcept { return position_; }
    std::string_view Error() const noexcept { return error_; }

private:
    std::uint64_t session_;
    std::span<const AxisAction> actions_;
    std::size_t position_ = 0;
    bool accepted_ = false;
    std::string error_;
};

}  // namespace ark
