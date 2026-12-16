/*
    A fast filter which skips memory that can not match.

    This file is part of libscanmem.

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

#include "config.h"

#include <string.h>

#include "common.h"
#include "scanfilter.h"

/* The compiler turns this into whatever vector instructions the CPU has */
typedef uint8_t block_t __attribute__((vector_size(SCAN_FILTER_BLOCK)));

/* The complete patterns, which are only needed to choose the bytes to compare */
typedef struct {
    size_t count;
    struct {
        size_t length;
        uint8_t bytes[sizeof(uint64_t)];
    } items[SCAN_FILTER_MAX_PATTERNS];
} number_patterns_t;

/* Add the number at `value`, unless another pattern finds all of its matches */
static void add_number(number_patterns_t *numbers, const void *value, size_t length, bool reverse)
{
    uint8_t bytes[sizeof(uint64_t)];

    for (size_t i = 0; i < length; i++)
        bytes[i] = ((const uint8_t *)value)[reverse ? length - 1 - i : i];

    for (size_t i = 0; i < numbers->count; i++) {
        /* The shorter ones are added first, so this does not have to look for
           an existing pattern which is longer than the new one. */
        if (numbers->items[i].length <= length &&
            memcmp(numbers->items[i].bytes, bytes, numbers->items[i].length) == 0)
            return;
    }

    numbers->items[numbers->count].length = length;
    memcpy(numbers->items[numbers->count].bytes, bytes, length);
    numbers->count++;
}

/* Choose the bytes to compare. `wildcards` may be NULL.
   Returns false if there are only wildcards, as everything would match then. */
static bool add_pattern(scan_filter_t *filter, const uint8_t *bytes,
                        const wildcard_t *wildcards, size_t length)
{
    uint8_t *offsets = filter->patterns[filter->num_patterns].offsets;
    uint8_t *values = filter->patterns[filter->num_patterns].bytes;
    size_t count = 0;

    length = MIN(length, SCAN_FILTER_LOOKAHEAD + 1);

    /* Prefer bytes which are not zero, because memory is full of zeros */
    for (int zeros = 0; zeros <= 1; zeros++) {
        for (size_t i = 0; i < length && count < SCAN_FILTER_CHECKS; i++) {
            if ((wildcards && wildcards[i] != FIXED) || (bytes[i] == 0) != zeros)
                continue;
            offsets[count] = i;
            values[count] = bytes[i];
            count++;
        }
    }
    if (count == 0)
        return false;

    /* Repeat the first one, such that the number of comparisons is constant */
    for (; count < SCAN_FILTER_CHECKS; count++) {
        offsets[count] = offsets[0];
        values[count] = values[0];
    }
    filter->num_patterns++;
    return true;
}

bool scan_filter_init(scan_filter_t *filter, scan_data_type_t dt, scan_match_type_t mt,
                      const uservalue_t *uval, bool reverse_endianness)
{
    number_patterns_t numbers = { 0 };
    match_flags flags;

    filter->num_patterns = 0;
    if (mt != MATCHEQUALTO || uval == NULL)
        return false;

    switch (dt) {
    case BYTEARRAY:
        return add_pattern(filter, uval->bytearray_value, uval->wildcard_value, uval->flags);
    case STRING:
        return add_pattern(filter, (const uint8_t *)uval->string_value, NULL, uval->flags);
    case ANYNUMBER:  flags = flags_all;     break;
    case ANYINTEGER: flags = flags_integer; break;
    case ANYFLOAT:   flags = flags_float;   break;
    case INTEGER8:   flags = flags_i8b;     break;
    case INTEGER16:  flags = flags_i16b;    break;
    case INTEGER32:  flags = flags_i32b;    break;
    case INTEGER64:  flags = flags_i64b;    break;
    case FLOAT32:    flags = flag_f32b;     break;
    case FLOAT64:    flags = flag_f64b;     break;
    default:         return false;
    }
    flags &= uval->flags;

#define ADD_NUMBER(flag, field) \
    if (flags & (flag)) \
        add_number(&numbers, &uval->field, sizeof(uval->field), reverse_endianness)

/* The negative zero is equal to zero, but it has other bytes */
#define ADD_FLOAT(flag, field) \
    ADD_NUMBER(flag, field); \
    if ((flags & (flag)) && uval->field == 0) { \
        uservalue_t negated = { .field = -uval->field }; \
        add_number(&numbers, &negated.field, sizeof(negated.field), reverse_endianness); \
    }

    ADD_NUMBER(flag_u8b,  uint8_value);
    ADD_NUMBER(flag_s8b,  int8_value);
    ADD_NUMBER(flag_u16b, uint16_value);
    ADD_NUMBER(flag_s16b, int16_value);
    ADD_NUMBER(flag_u32b, uint32_value);
    ADD_NUMBER(flag_s32b, int32_value);
    ADD_FLOAT(flag_f32b,  float32_value);
    ADD_NUMBER(flag_u64b, uint64_value);
    ADD_NUMBER(flag_s64b, int64_value);
    ADD_FLOAT(flag_f64b,  float64_value);

#undef ADD_FLOAT
#undef ADD_NUMBER

    for (size_t i = 0; i < numbers.count; i++)
        add_pattern(filter, numbers.items[i].bytes, NULL, numbers.items[i].length);

    return filter->num_patterns > 0;
}

/* Keep this free of local arrays. The compiler would put the blocks on the stack,
   and the filter was up to 3 times slower when they had an unlucky address there. */
static inline block_t equal_bytes(const uint8_t *memory, const block_t *expected)
{
    block_t block;

    memcpy(&block, memory, sizeof(block));
    return (block_t)(block == *expected);
}

size_t scan_filter_skip(const scan_filter_t *filter, const uint8_t *memory, size_t max)
{
    const size_t num_patterns = filter->num_patterns;
    block_t bytes[SCAN_FILTER_MAX_PATTERNS][SCAN_FILTER_CHECKS];
    size_t pos;

    for (size_t i = 0; i < num_patterns; i++)
        for (size_t j = 0; j < SCAN_FILTER_CHECKS; j++)
            memset(&bytes[i][j], filter->patterns[i].bytes[j], sizeof(block_t));

    for (pos = 0; pos + SCAN_FILTER_BLOCK <= max; pos += SCAN_FILTER_BLOCK) {
        block_t candidates = { 0 };
        uint64_t any[sizeof(block_t) / sizeof(uint64_t)];

        for (size_t i = 0; i < num_patterns; i++) {
            const uint8_t *offsets = filter->patterns[i].offsets;

            candidates |= equal_bytes(memory + pos + offsets[0], &bytes[i][0]) &
                          equal_bytes(memory + pos + offsets[1], &bytes[i][1]) &
                          equal_bytes(memory + pos + offsets[2], &bytes[i][2]) &
                          equal_bytes(memory + pos + offsets[3], &bytes[i][3]);
        }
        memcpy(any, &candidates, sizeof(any));
        if (any[0] | any[1])
            break;
    }
    return pos;
}
