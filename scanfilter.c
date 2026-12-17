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

/* The flags that the matches of a scan can have */
static match_flags number_flags(scan_data_type_t dt)
{
    switch (dt) {
    case ANYNUMBER:  return flags_all;
    case ANYINTEGER: return flags_integer;
    case ANYFLOAT:   return flags_float;
    case INTEGER8:   return flags_i8b;
    case INTEGER16:  return flags_i16b;
    case INTEGER32:  return flags_i32b;
    case INTEGER64:  return flags_i64b;
    case FLOAT32:    return flag_f32b;
    case FLOAT64:    return flag_f64b;
    default:         return flags_empty;    /* not a number */
    }
}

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
    default:
        break;
    }
    flags = number_flags(dt) & uval->flags;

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

bool change_filter_init(change_filter_t *filter, scan_data_type_t dt, scan_match_type_t mt)
{
    filter->flags = number_flags(dt);
    if (filter->flags == flags_empty)
        return false;

    filter->width = (filter->flags & flags_64b) ? 8 :
                    (filter->flags & flags_32b) ? 4 :
                    (filter->flags & flags_16b) ? 2 : 1;

    switch (mt) {
    case MATCHNOTCHANGED:
        filter->result = UNCHANGED_IS_MATCH;
        break;
    case MATCHCHANGED:
    case MATCHINCREASED:
    case MATCHDECREASED:
        filter->result = UNCHANGED_IS_NO_MATCH;
        break;
    default:
        return false;
    }

    /* NaN is not equal to itself, so it always counts as changed */
    filter->check_nan = (filter->flags & flags_float) &&
                        (mt == MATCHCHANGED || mt == MATCHNOTCHANGED);
    return true;
}

#if defined(__clang__)
# define SHUFFLE(a, b, ...) __builtin_shufflevector(a, b, __VA_ARGS__)
#else
# define SHUFFLE(a, b, ...) __builtin_shuffle(a, b, (block_t){ __VA_ARGS__ })
#endif

/* Interleave 8 bytes of `a` with 8 bytes of `b` */
#define LOW_HIGH(a, b) SHUFFLE(a, b, 0, 24, 1, 25, 2, 26, 3, 27, 4, 28, 5, 29, 6, 30, 7, 31)
#define HIGH_LOW(a, b) SHUFFLE(a, b, 8, 16, 9, 17, 10, 18, 11, 19, 12, 20, 13, 21, 14, 22, 15, 23)

/* Returns the index of the first byte which is not zero, or the size if all are */
static inline size_t first_nonzero(const block_t *block)
{
    uint64_t halves[sizeof(block_t) / sizeof(uint64_t)];

    memcpy(halves, block, sizeof(halves));
    for (size_t i = 0; i < 2; i++) {
        if (halves[i] == 0)
            continue;
#if __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
        return 8 * i + __builtin_clzll(halves[i]) / 8;
#else
        return 8 * i + __builtin_ctzll(halves[i]) / 8;
#endif
    }
    return sizeof(block_t);
}

/* The parameters are constant where this is inlined, so that each variant does
   only what it needs. */
static inline __attribute__((always_inline)) size_t
unchanged_run(const uint8_t *memory, const old_value_and_match_info *old, size_t max,
              bool check_flags, bool check_nan, match_flags flags)
{
    const match_flags other_flags = ~flags;
    block_t other_flags_1, other_flags_2;
    size_t pos;

    memset(&other_flags_1, ((const uint8_t *)&other_flags)[0], sizeof(block_t));
    memset(&other_flags_2, ((const uint8_t *)&other_flags)[1], sizeof(block_t));

    for (pos = 0; pos + SCAN_FILTER_BLOCK <= max; pos += SCAN_FILTER_BLOCK) {
        const uint8_t *elements = (const uint8_t *)(old + pos);
        block_t a, b, c, stop, now;

        /* Each element has 3 bytes: the old value and two bytes of flags. This
           sorts them by interleaving the first half with the second half 4 times,
           because even the oldest x86-64 CPUs have a fast instruction for that. */
        memcpy(&a, elements, sizeof(block_t));
        memcpy(&b, elements + sizeof(block_t), sizeof(block_t));
        memcpy(&c, elements + 2 * sizeof(block_t), sizeof(block_t));
        for (int i = 0; i < 4; i++) {
            block_t first = LOW_HIGH(a, b), second = HIGH_LOW(a, c), third = LOW_HIGH(b, c);
            a = first;
            b = second;
            c = third;
        }

        memcpy(&now, memory + pos, sizeof(block_t));
        stop = now ^ a;

        if (check_flags)
            stop |= (block_t)((b | c) == 0) | (b & other_flags_1) | (c & other_flags_2);

        if (check_nan) {
            /* The last two bytes of every NaN look like this, but also those of
               some other numbers. That is fine, as it only ends the run earlier. */
            block_t next;
            memcpy(&next, memory + pos + 1, sizeof(block_t));
#if __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
            stop |= (block_t)((now | 0x80) == 0xff) & (block_t)(next >= 0x80);
#else
            stop |= (block_t)(now >= 0x80) & (block_t)((next | 0x80) == 0xff);
#endif
        }

        size_t first = first_nonzero(&stop);
        if (first < sizeof(block_t))
            return pos + first;
    }
    return pos;
}

size_t change_filter_run(const change_filter_t *filter, const uint8_t *memory,
                         const old_value_and_match_info *old, size_t max)
{
    const match_flags flags = filter->flags;

    if (filter->result == UNCHANGED_IS_MATCH) {
        return filter->check_nan ? unchanged_run(memory, old, max, true, true, flags)
                                 : unchanged_run(memory, old, max, true, false, flags);
    }
    return filter->check_nan ? unchanged_run(memory, old, max, false, true, flags)
                             : unchanged_run(memory, old, max, false, false, flags);
}
