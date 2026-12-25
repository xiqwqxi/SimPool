#pragma once

#include "il2cpp.h"

namespace ark {

// Both the paused UI and its replay use the original synchronous deployment path.
class ImmediateDeployment final {
public:
    ImmediateDeployment(il2cpp::Runtime& runtime, il2cpp::Object* queue) : runtime_(runtime) {
        if (queue == nullptr || !runtime_.GetField<bool>(queue, "m_shouldQueueOps")) return;
        auto* entries = runtime_.GetField<il2cpp::Object*>(queue, "m_queue");
        const auto count = *static_cast<const std::int32_t*>(runtime_.Unbox(runtime_.Call(entries, "get_Count")));
        if (count != 0) {
            blocked_ = true;
            return;
        }
        runtime_.SetField(queue, "m_shouldQueueOps", false);
        queue_ = queue;
    }

    ~ImmediateDeployment() {
        if (queue_ != nullptr) runtime_.SetField(queue_, "m_shouldQueueOps", true);
    }

    ImmediateDeployment(const ImmediateDeployment&) = delete;
    ImmediateDeployment& operator=(const ImmediateDeployment&) = delete;

    bool Blocked() const { return blocked_; }

private:
    il2cpp::Runtime& runtime_;
    il2cpp::Object* queue_ = nullptr;
    bool blocked_ = false;
};

}  // namespace ark
