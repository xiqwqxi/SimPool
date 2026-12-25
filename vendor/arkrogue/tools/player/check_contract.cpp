#include "../../src/arkrogue/player/native/control_wire.h"
#include "../../src/arkrogue/player/native/protocol.h"
#include "contract_examples.h"
#include <iostream>

int main() {
    for (const auto& sample : ContractExamples) {
        ark::ControlRequest request;
        if (ark::ParseControlRequest(sample.wire, request) != sample.valid) {
            std::cerr << "Request parse mismatch: " << sample.wire << '\n';
            return 1;
        }
    }
    for (int value = 0; value <= 10; ++value) {
        if (ark::PlayerStateName(static_cast<ark::BattleStartupState>(value)) == "Unknown") return 2;
    }
    ark::ControlRequest request{"end", 1, 3, {}};
    if (ark::CheckControlIdentity(request, 2, 3) != "stale_session") return 3;
    if (ark::CheckControlIdentity(request, 1, 4) != "invalid_sequence") return 4;
    if (!ark::CheckControlIdentity(request, 1, 3).empty()) return 5;
    std::cout << "Native Player contract: OK\n";
}
