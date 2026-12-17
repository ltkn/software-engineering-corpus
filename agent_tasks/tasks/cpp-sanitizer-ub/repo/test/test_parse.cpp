#include "parse.h"
#include <cassert>
#include <iostream>

int main() {
    auto ok = parse_csv_numbers("1, -2, 30");
    assert(ok && *ok == std::vector<long long>({1, -2, 30}));
    assert(!parse_csv_numbers("1,"));
    assert(!parse_csv_numbers("  ,1"));
    assert(!parse_csv_numbers("1,,2"));
    assert(!parse_csv_numbers("12x"));
    assert(!parse_csv_numbers("-"));
    auto trailing = parse_csv_numbers("1,2  ");
    assert(trailing && *trailing == std::vector<long long>({1, 2}));
    std::cout << "parse tests passed\n";
}
