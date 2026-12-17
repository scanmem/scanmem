/*
    Test that the scan filters agree with the scan routines

    This library is free software: you can redistribute it and/or modify
    it under the terms of the GNU Lesser General Public License as published
    by the Free Software Foundation; either version 3 of the License, or
    (at your option) any later version.

    This library is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU Lesser General Public License for more details.

    You should have received a copy of the GNU Lesser General Public License
    along with this library.  If not, see <http://www.gnu.org/licenses/>.
*/

#include <stdio.h>
#include <stdlib.h>

#include "scanmem.h"
#include "../scanfilter.c"
#include "../scanroutines.c"
#include "../value.c"

/* show_message.c uses the options in it */
globals_t sm_globals;

#define CHECK(cond) \
    do { \
        if (!(cond)) { \
            fprintf(stderr, "FAILED at line %d: %s\n", __LINE__, #cond); \
            exit(1); \
        } \
    } while (0)

#define MEMORY_BYTES 4096
/* the scan routines may look at this many bytes after the last address */
#define PADDING 64

static uint8_t memory[MEMORY_BYTES + PADDING];
static uint32_t noise_state = 1;

static uint8_t noise(void)
{
    noise_state = noise_state * 1664525 + 1013904223;
    return noise_state >> 24;
}

/* Returns the number of addresses that were skipped */
static size_t check_memory(scan_data_type_t dt, const uservalue_t *uval, bool reverse)
{
    scan_routine_t routine = sm_get_scanroutine(dt, MATCHEQUALTO, uval->flags, reverse);
    scan_filter_t filter;
    size_t total = 0;

    CHECK(routine);
    CHECK(scan_filter_init(&filter, dt, MATCHEQUALTO, uval, reverse));

    for (size_t pos = 0; pos < MEMORY_BYTES; ) {
        size_t max = MEMORY_BYTES - pos;
        size_t skipped = scan_filter_skip(&filter, memory + pos, max);

        CHECK(skipped <= max && skipped % SCAN_FILTER_BLOCK == 0);
        for (size_t i = 0; i < skipped; i++) {
            match_flags flags = flags_empty;
            CHECK(routine((const mem64_t *)(memory + pos + i), PADDING, NULL, uval, &flags) == 0);
        }
        total += skipped;
        /* an odd step, such that matches are at every position of a block */
        pos += skipped + 7;
    }
    return total;
}

/* Fill the memory, with the `length` bytes at `value` at some places */
static void fill_memory(const void *value, size_t length, bool zeros, bool reverse)
{
    for (size_t i = 0; i < sizeof(memory); i++)
        memory[i] = zeros ? 0 : noise();

    for (size_t pos = 0; length && pos + length <= MEMORY_BYTES; pos += length + noise()) {
        for (size_t i = 0; i < length; i++)
            memory[pos + i] = ((const uint8_t *)value)[reverse ? length - 1 - i : i];
    }
}

static void test_number(const char *text)
{
    uservalue_t uval;
    CHECK(parse_uservalue_number(text, &uval));

    const double negated_f64 = -uval.float64_value;
    const float negated_f32 = -uval.float32_value;
    const struct { const void *value; size_t length; } plants[] = {
        { &uval.uint8_value, 1 },   { &uval.int8_value, 1 },
        { &uval.uint16_value, 2 },  { &uval.int16_value, 2 },
        { &uval.uint32_value, 4 },  { &uval.int32_value, 4 },
        { &uval.uint64_value, 8 },  { &uval.int64_value, 8 },
        { &uval.float32_value, 4 }, { &uval.float64_value, 8 },
        { &negated_f32, 4 },        { &negated_f64, 8 },
        { NULL, 0 },
    };
    const match_flags possible[] = {
        [ANYNUMBER] = flags_all,   [ANYINTEGER] = flags_integer, [ANYFLOAT] = flags_float,
        [INTEGER8] = flags_i8b,    [INTEGER16] = flags_i16b,     [INTEGER32] = flags_i32b,
        [INTEGER64] = flags_i64b,  [FLOAT32] = flag_f32b,        [FLOAT64] = flag_f64b,
    };

    for (int dt = ANYNUMBER; dt <= FLOAT64; dt++) {
        if (!(uval.flags & possible[dt]))
            continue;
        for (size_t i = 0; i < sizeof(plants) / sizeof(plants[0]); i++) {
            for (int option = 0; option < 4; option++) {
                bool zeros = option & 1, reverse = option & 2;
                fill_memory(plants[i].value, plants[i].length, zeros, reverse);
                check_memory(dt, &uval, reverse);
            }
        }
    }
}

static void test_string(const char *text, size_t length)
{
    uservalue_t uval = { .string_value = text, .flags = length };

    for (int zeros = 0; zeros <= 1; zeros++) {
        fill_memory(text, length, zeros, false);
        check_memory(STRING, &uval, false);
    }
}

static void test_bytearray(const uint8_t *bytes, const wildcard_t *wildcards, size_t length)
{
    uservalue_t uval = { .bytearray_value = bytes, .wildcard_value = wildcards, .flags = length };

    for (int zeros = 0; zeros <= 1; zeros++) {
        fill_memory(bytes, length, zeros, false);
        check_memory(BYTEARRAY, &uval, false);
    }
}

/* The filter would be useless if it skipped nothing */
static void test_skips(void)
{
    uservalue_t uval;
    const int types[] = { ANYNUMBER, INTEGER32, INTEGER64, FLOAT32, FLOAT64 };

    CHECK(parse_uservalue_number("77", &uval));
    fill_memory(NULL, 0, true, false);
    for (size_t i = 0; i < sizeof(types) / sizeof(types[0]); i++)
        CHECK(check_memory(types[i], &uval, false) == MEMORY_BYTES);

    /* less than a block can not be skipped */
    scan_filter_t filter;
    CHECK(scan_filter_init(&filter, INTEGER32, MATCHEQUALTO, &uval, false));
    CHECK(scan_filter_skip(&filter, memory, 0) == 0);
    CHECK(scan_filter_skip(&filter, memory, SCAN_FILTER_BLOCK - 1) == 0);
    CHECK(scan_filter_skip(&filter, memory, SCAN_FILTER_BLOCK) == SCAN_FILTER_BLOCK);
}

static void test_unsupported(void)
{
    uservalue_t uval;
    scan_filter_t filter;
    const uint8_t bytes[4] = { 0 };
    const wildcard_t wildcards[4] = { WILDCARD, WILDCARD, WILDCARD, WILDCARD };
    uservalue_t anything = { .bytearray_value = bytes, .wildcard_value = wildcards, .flags = 4 };

    CHECK(parse_uservalue_number("77", &uval));
    for (int mt = MATCHANY; mt <= MATCHDECREASEDBY; mt++)
        CHECK(scan_filter_init(&filter, INTEGER32, mt, &uval, false) == (mt == MATCHEQUALTO));
    CHECK(!scan_filter_init(&filter, INTEGER32, MATCHEQUALTO, NULL, false));
    CHECK(!scan_filter_init(&filter, BYTEARRAY, MATCHEQUALTO, &anything, false));
}

/* The matches of a snapshot, plus what the scan routines may look at after them */
static old_value_and_match_info old_matches[MEMORY_BYTES + PADDING];

/* Returns the number of bytes that were in a run */
static size_t check_changes(scan_data_type_t dt, scan_match_type_t mt)
{
    scan_routine_t routine = sm_get_scanroutine(dt, mt, flags_empty, false);
    change_filter_t filter;
    size_t total = 0;

    CHECK(routine);
    CHECK(change_filter_init(&filter, dt, mt));

    for (size_t pos = 0; pos < MEMORY_BYTES; ) {
        size_t max = MEMORY_BYTES - pos;
        size_t run = change_filter_run(&filter, memory + pos, old_matches + pos, max);

        CHECK(run <= max);
        for (size_t i = pos; i + filter.width <= pos + run; i++) {
            match_flags flags = flags_empty;
            value_t old = { .flags = old_matches[i].match_info };

            for (size_t j = 0; j < sizeof(old.bytes); j++)
                old.bytes[j] = old_matches[i + j].old_value;

            unsigned int length = routine((const mem64_t *)(memory + i), sizeof(old.bytes),
                                          &old, NULL, &flags);
            if (mt == MATCHNOTCHANGED)
                CHECK(length > 0 && flags == old_matches[i].match_info);
            else
                CHECK(length == 0);
        }
        total += run;
        /* an odd step, such that changes are at every position of a block */
        pos += run + 7;
    }
    return total;
}

static void test_changes(void)
{
    const uint32_t nans[] = { 0x7fc00000, 0xffffffff, 0x7f800001, 0xff800001 };
    const uint64_t long_nans[] = { 0x7ff8000000000000, 0x7ff0000000000001, 0xfff0000000000001 };
    const scan_match_type_t match_types[] = { MATCHNOTCHANGED, MATCHCHANGED,
                                              MATCHINCREASED, MATCHDECREASED };
    const match_flags possible[] = {
        [ANYNUMBER] = flags_all,   [ANYINTEGER] = flags_integer, [ANYFLOAT] = flags_float,
        [INTEGER8] = flags_i8b,    [INTEGER16] = flags_i16b,     [INTEGER32] = flags_i32b,
        [INTEGER64] = flags_i64b,  [FLOAT32] = flag_f32b,        [FLOAT64] = flag_f64b,
    };
    enum { NOTHING, NAN32, NAN64, OLD_VALUES, NO_FLAGS, OTHER_FLAGS, NUM_CASES };

    for (int dt = ANYNUMBER; dt <= FLOAT64; dt++) {
        for (int test_case = NOTHING; test_case < NUM_CASES; test_case++) {
            for (int zeros = 0; zeros <= 1; zeros++) {
                if (test_case == NAN32)
                    fill_memory(&nans[noise() % 4], sizeof(nans[0]), zeros, false);
                else if (test_case == NAN64)
                    fill_memory(&long_nans[noise() % 3], sizeof(long_nans[0]), zeros, false);
                else
                    fill_memory(NULL, 0, zeros, false);

                for (size_t i = 0; i < MEMORY_BYTES + PADDING; i++) {
                    old_matches[i].old_value = memory[i];
                    old_matches[i].match_info = possible[dt];
                }
                for (size_t i = noise(); i < MEMORY_BYTES; i += 1 + noise()) {
                    if (test_case == OLD_VALUES)
                        old_matches[i].old_value += noise() | 1;
                    else if (test_case == NO_FLAGS)
                        old_matches[i].match_info = flags_empty;
                    else if (test_case == OTHER_FLAGS)
                        old_matches[i].match_info ^= 1 << (noise() % 10);
                }

                for (size_t i = 0; i < sizeof(match_types) / sizeof(match_types[0]); i++) {
                    size_t total = check_changes(dt, match_types[i]);

                    /* it would be useless if it found nothing */
                    CHECK(total > 0);
                    if (test_case == NOTHING && zeros)
                        CHECK(total == MEMORY_BYTES);
                }
            }
        }
    }

    /* less than a block is not tested */
    change_filter_t filter;
    CHECK(change_filter_init(&filter, INTEGER8, MATCHCHANGED));
    CHECK(change_filter_run(&filter, memory, old_matches, 0) == 0);
    CHECK(change_filter_run(&filter, memory, old_matches, SCAN_FILTER_BLOCK - 1) == 0);

    for (int mt = MATCHANY; mt <= MATCHDECREASEDBY; mt++) {
        bool supported = mt >= MATCHNOTCHANGED && mt <= MATCHDECREASED;
        CHECK(change_filter_init(&filter, ANYNUMBER, mt) == supported);
        CHECK(!change_filter_init(&filter, BYTEARRAY, mt));
        CHECK(!change_filter_init(&filter, STRING, mt));
    }
}

int main(void)
{
    const char *numbers[] = {
        "0", "-0.0", "1", "-1", "77", "-77", "128", "255", "256", "-129", "65535", "65536", "1000000",
        "-40000", "0x12345678", "4294967295", "4294967296", "-9223372036854775808",
        "18446744073709551615", "0.5", "-0.5", "77.25", "1e30", "-1e300",
    };
    const char text[] = "aab The quick brown fox jumps";
    const uint8_t bytes[] = { 0, 1, 0, 0, 0xff, 0x7f, 0, 3, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 9, 8 };
    wildcard_t wildcards[sizeof(bytes)];

    for (size_t i = 0; i < sizeof(numbers) / sizeof(numbers[0]); i++)
        test_number(numbers[i]);

    for (size_t length = 1; length < sizeof(text); length++)
        test_string(text, length);

    for (int every = 2; every <= 5; every++) {
        uint8_t masked[sizeof(bytes)];
        for (size_t i = 0; i < sizeof(bytes); i++) {
            wildcards[i] = i % every == 1 ? WILDCARD : FIXED;
            masked[i] = bytes[i] & wildcards[i];
        }
        for (size_t length = 1; length <= sizeof(bytes); length++)
            test_bytearray(masked, wildcards, length);
    }

    test_skips();
    test_unsupported();
    test_changes();
    return 0;
}
