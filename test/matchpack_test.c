/*
    Test the compression of matches arrays in the background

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

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>

/* let malloc() fail on demand, in several threads */
static int mallocs_left = -1;

static void *test_malloc(size_t size)
{
    int left = __atomic_load_n(&mallocs_left, __ATOMIC_RELAXED);

    while (left > 0 && !__atomic_compare_exchange_n(&mallocs_left, &left, left - 1, false,
                                                    __ATOMIC_RELAXED, __ATOMIC_RELAXED))
        ;
    return left == 0 ? NULL : malloc(size);
}

/* included first, since only the calls in matchpack.c should fail */
#include "targetmem.h"
#define malloc test_malloc
#include "../matchpack.c"
#undef malloc

#define CHECK(cond) \
    do { \
        if (!(cond)) { \
            fprintf(stderr, "FAILED at line %d: %s\n", __LINE__, #cond); \
            exit(1); \
        } \
    } while (0)

#if HAVE_LZ4

enum content { ZEROS, NOISE, MIXED };

/* The content is not valid matches, but it does not matter for the compression */
static matches_and_old_values_array *new_array(size_t bytes, enum content content)
{
    matches_and_old_values_array *array = malloc(bytes);
    uint32_t noise = 1;

    CHECK(array);
    memset(array, 0, bytes);
    for (size_t i = sizeof(*array); i < bytes; i++) {
        noise = noise * 1664525 + 1013904223;
        /* every other block for MIXED */
        if (content == NOISE || (content == MIXED && i / BLOCK_BYTES % 2))
            ((uint8_t *)array)[i] = noise >> 24;
    }
    array->bytes_allocated = bytes;
    array->max_needed_bytes = bytes;
    return array;
}

static void test_pack(size_t bytes, enum content content, int num_mallocs)
{
    matches_and_old_values_array *array = new_array(bytes, content);
    matches_and_old_values_array *expected = new_array(bytes, content);
    matches_and_old_values_array *replaced = malloc(100);
    match_pack_t *pack;
    size_t last_size = 0;

    mallocs_left = num_mallocs;
    pack = match_pack_start(array);
    CHECK(pack);

    for (size_t pos = 0; pos < bytes; pos += 300001) {
        /* what is not read yet has to be intact */
        CHECK(memcmp((char *)array + pos, (char *)expected + pos, bytes - pos) == 0);
        match_pack_advance(pack, (char *)array + pos);
        CHECK(match_pack_size(pack) >= last_size);
        last_size = match_pack_size(pack);
    }
    match_pack_finish(pack);
    mallocs_left = -1;

    CHECK(match_pack_size(pack) >= last_size);
    CHECK(match_pack_size(pack) <= bytes);
    if (content == ZEROS && num_mallocs < 0)
        CHECK(match_pack_size(pack) < bytes / 100);
    if (content == NOISE || num_mallocs == 0)
        CHECK(match_pack_size(pack) == bytes);

    array = match_pack_restore(pack, &replaced);
    CHECK(array && replaced == NULL);
    CHECK(memcmp(array, expected, bytes) == 0);
    free(array);
    free(expected);
}

int main(void)
{
    const size_t sizes[] = { BLOCK_BYTES, BLOCK_BYTES + 1, 5 * BLOCK_BYTES - 1,
                             6 * BLOCK_BYTES + 12345 };
    matches_and_old_values_array *array;
    match_pack_t *pack;

    for (size_t i = 0; i < sizeof(sizes) / sizeof(*sizes); i++) {
        for (enum content content = ZEROS; content <= MIXED; content++) {
            /* with enough memory, and without it from the start or later on */
            for (int num_mallocs = -1; num_mallocs <= 6; num_mallocs++)
                test_pack(sizes[i], content, num_mallocs);
        }
    }

    /* too small */
    array = new_array(BLOCK_BYTES - 1, ZEROS);
    CHECK(match_pack_start(array) == NULL);
    free(array);

    /* freed without being restored, with and without blocks left in the array */
    for (enum content content = ZEROS; content <= MIXED; content++) {
        pack = match_pack_start(new_array(3 * BLOCK_BYTES, content));
        CHECK(pack);
        match_pack_finish(pack);
        match_pack_free(pack);
    }

    return 0;
}

#else /* !HAVE_LZ4 */

int main(void)
{
    return 77;  /* skipped */
}

#endif
