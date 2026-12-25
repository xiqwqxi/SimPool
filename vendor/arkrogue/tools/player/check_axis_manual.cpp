#include "../../src/arkrogue/player/native/battle_axis.h"

#include <array>
#include <stdexcept>

namespace {
using namespace ark;

void Require(bool ok) {
    if (!ok) throw std::runtime_error("manual axis contract check failed");
}

AxisAction Deploy(std::string id, std::uint32_t frame, std::uint32_t seq, AxisPhase phase) {
    return {std::move(id), frame, phase, seq, 0, 2, 3, "right"};
}

bool RejectsPlan(std::span<const AxisAction> actions) {
    try { CheckAxisActions(actions, 2); }
    catch (const std::runtime_error&) { return true; }
    return false;
}
}  // namespace

int main() {
    Require(AxisAttemptIdValid("a410e907e17a4b07999386180983d51d"));
    Require(!AxisAttemptIdValid("a410e907-e17a-4b07-9993-86180983d51d"));
    Require(!AxisAttemptIdValid("../10e907-e17a-4b07-9993-86180983d51"));
    Require(!AxisAttemptIdValid("A410e907e17a4b07999386180983d51d"));

    const std::array queued{Deploy("A", 30, 0, AxisPhase::Queue),
                            Deploy("B", 30, 7, AxisPhase::Queue)};
    CheckAxisActions(queued, 2);
    Require(ManualAxisUnsupported(queued) == "manual_queue_frame_uncalibrated");
    Require(ManualAxisUnsupported(queued, {.queue = true}) == "manual_same_frame_queue_uncalibrated");
    std::array invalid = queued;
    invalid[1].phase = AxisPhase::PausedUi;
    Require(RejectsPlan(invalid));
    invalid = queued;
    invalid[1].action_id = "A";
    Require(RejectsPlan(invalid));
    invalid = queued;
    invalid[1].seq = 0;
    Require(RejectsPlan(invalid));
    invalid = queued;
    invalid[1].slot = 2;
    Require(RejectsPlan(invalid));
    invalid = queued;
    invalid[1].seq = static_cast<std::uint32_t>(AxisActionLimit);
    Require(RejectsPlan(invalid));
    invalid = queued;
    invalid[1].action_id = "B.side";
    Require(RejectsPlan(invalid));

    const std::array paused{Deploy("A", 30, 0, AxisPhase::PausedUi),
                            Deploy("B", 30, 1, AxisPhase::PausedUi)};
    const AxisFrameObservation due{42, 30, true, true};
    ManualAxisCursor closed(42, paused, {});
    Require(closed.Observe(due) == AxisCursorState::Rejected);
    Require(closed.Error() == "manual_paused_ui_uncalibrated");
    Require(!closed.Accept(due));

    ManualAxisCursor manual(42, paused, {.paused_ui = true});
    Require(manual.Observe({42, 29, true, true}) == AxisCursorState::BeforeFrame);
    Require(manual.Observe({41, 30, true, true}) == AxisCursorState::WrongSession);
    Require(manual.Observe(due) == AxisCursorState::Ready);
    Require(manual.Accept(due));
    Require(!manual.Accept(due));
    Require(manual.Observe(due) == AxisCursorState::AwaitEvidence);
    Require(!manual.Confirm(42, "A", std::nullopt, 30));
    Require(!manual.Confirm(42, "A", 30, std::nullopt));
    Require(!manual.Confirm(41, "A", 30, 30));
    Require(!manual.Confirm(42, "B", 30, 30));
    Require(manual.VerifiedPrefix() == 0);
    Require(manual.Confirm(42, "A", 30, 30));
    Require(manual.VerifiedPrefix() == 1);
    Require(manual.NextAction()->action_id == "B");
    Require(manual.Observe({42, 30, true, false}) == AxisCursorState::Rejected);
    Require(manual.Error() == "pending_operation_exists");
    Require(manual.VerifiedPrefix() == 1);
    Require(!manual.Accept(due));

    const std::array reversed{Deploy("B", 30, 0, AxisPhase::PausedUi),
                              Deploy("A", 30, 1, AxisPhase::PausedUi)};
    ManualAxisCursor same_frame(42, reversed, {.paused_ui = true});
    Require(same_frame.NextAction()->action_id == "B");
    Require(same_frame.Accept(due) && same_frame.Confirm(42, "B", 30, 30));
    Require(same_frame.NextAction()->action_id == "A");
    Require(same_frame.Accept(due) && same_frame.Confirm(42, "A", 30, 30));
    Require(same_frame.Observe(due) == AxisCursorState::Complete);
    Require(same_frame.VerifiedPrefix() == 2);

    ManualAxisCursor missed(42, paused, {.paused_ui = true});
    Require(missed.Observe({42, 31, true, true}) == AxisCursorState::Rejected);
    Require(missed.Error() == "missed_frame");
    ManualAxisCursor slipped(42, paused, {.paused_ui = true});
    Require(slipped.Accept(due));
    Require(!slipped.Confirm(42, "A", 30, 31));
    Require(slipped.Error() == "action_frame_mismatch");
    Require(slipped.VerifiedPrefix() == 0);
    ManualAxisCursor pause_lost(42, paused, {.paused_ui = true});
    Require(pause_lost.Observe({42, 30, false, true}) == AxisCursorState::Rejected);
    Require(pause_lost.Error() == "manual_pause_lost");
}
