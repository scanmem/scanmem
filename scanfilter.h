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

#ifndef SCANFILTER_H
#define SCANFILTER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "scanroutines.h"
#include "targetmem.h"
#include "value.h"

/* The filter tests this many addresses at once */
#define SCAN_FILTER_BLOCK 16
/* It looks at up to this many bytes after the last address that it tests */
#define SCAN_FILTER_LOOKAHEAD 15

/* Bytes to compare per pattern. More would rarely reject any more addresses. */
#define SCAN_FILTER_CHECKS 4
/* 8 integers, and 2 for each float because of the negative zero */
#define SCAN_FILTER_MAX_PATTERNS 12

typedef struct {
    size_t num_patterns;
    struct {
        uint8_t offsets[SCAN_FILTER_CHECKS];
        uint8_t bytes[SCAN_FILTER_CHECKS];
    } patterns[SCAN_FILTER_MAX_PATTERNS];
} scan_filter_t;

/* Prepare a filter for the scan with these parameters. Returns false if there is
   none, because only scans for an exact value can be filtered. */
bool scan_filter_init(scan_filter_t *filter, scan_data_type_t dt, scan_match_type_t mt,
                      const uservalue_t *uval, bool reverse_endianness);

/* Returns how many addresses from `memory` on certainly do not match. This is a
   multiple of SCAN_FILTER_BLOCK and at most `max`. The address after them may
   still not match, so the scan routine has to decide.
   `max` + SCAN_FILTER_LOOKAHEAD bytes of memory have to be readable. */
size_t scan_filter_skip(const scan_filter_t *filter, const uint8_t *memory, size_t max);

/* A filter for the scans which compare with the old value. If none of the bytes
   of a value changed, the result is known without looking at the number: */
typedef enum {
    UNCHANGED_IS_NO_MATCH,      /* changed, increased, decreased */
    UNCHANGED_IS_MATCH          /* not changed */
} unchanged_result_t;

/* It looks at this many bytes after the last one that it tests */
#define CHANGE_FILTER_LOOKAHEAD 1

typedef struct {
    unchanged_result_t result;
    size_t width;               /* of the largest number to scan for */
    bool check_nan;
    match_flags flags;          /* all that a match can have */
} change_filter_t;

/* Returns false if there is no such filter for the scan with these parameters */
bool change_filter_init(change_filter_t *filter, scan_data_type_t dt, scan_match_type_t mt);

/* Returns how many bytes from `memory` on are the same as in `old`, at most `max`.
   It can be less than there are, but never more. The numbers which are entirely in
   these bytes have the result of the filter. If that is UNCHANGED_IS_MATCH, their
   elements in `old` are exactly what has to be stored for the new matches.
   `max` + CHANGE_FILTER_LOOKAHEAD bytes of memory have to be readable. */
size_t change_filter_run(const change_filter_t *filter, const uint8_t *memory,
                         const old_value_and_match_info *old, size_t max);

#endif /* SCANFILTER_H */
