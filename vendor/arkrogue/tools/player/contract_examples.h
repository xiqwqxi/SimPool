#pragma once
#include <string_view>
struct ContractExample { std::string_view wire; bool valid; };
inline constexpr ContractExample ContractExamples[] = {
    {"status\n", true},
    {"start 1 2 D:\\验收 目录\\prepared.json\n", true},
    {"end 1 2\n", true},
    {"restart 1 2\n", true},
    {"quit 1 2\n", true},
    {"resources 1 2 D:\\验收 目录\\prepared.json\n", true},
    {"quit 0 1\n", true},
    {"resources 1 1\n", false},
    {"status", false},
    {"end 1 x\n", false},
    {"start 0 1 D:\\prepared.json\n", true},
    {"confirm_failure 1 2\n", true},
    {"confirm_failure 1 2 D:/record.json\n", false},
    {"save_record 1 2\n", true},
    {"save_record 1 2 D:/record.json\n", false},
    {"discard_record 1 2\n", true},
    {"discard_record 1 2 D:/record.json\n", false},
};
