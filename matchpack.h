/*
    Compression of matches arrays in the background.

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

#ifndef MATCHPACK_H
#define MATCHPACK_H

#include <stdbool.h>
#include <stddef.h>

#include "targetmem.h"

/* A matches array which is compressed while a scan still reads it */
typedef struct match_pack match_pack_t;

/* Start to compress `array` in another thread, and take ownership of it.
   Returns NULL, with the array untouched, if it is too small to be worth it,
   or if compression is not possible. */
match_pack_t *match_pack_start(matches_and_old_values_array *array);

/* Tell that nothing before `position` in the array will be read any more.
   Only that part is compressed and its memory freed. */
void match_pack_advance(match_pack_t *pack, const void *position);

/* Compress the rest, as the array will not be read any more, and wait for it.
   This has to be called before the functions below. */
void match_pack_finish(match_pack_t *pack);

/* Turn the pack back into the array, and free the pack. `*replaced` is freed
   and set to NULL first, such that both do not take up memory together.
   Returns NULL, with everything untouched, if memory ran out. */
matches_and_old_values_array *
match_pack_restore(match_pack_t *pack, matches_and_old_values_array **replaced);

void match_pack_free(match_pack_t *pack);

/* Bytes of memory that the pack takes up in the end. Before match_pack_finish()
   this is only for the part that has been dealt with, so it still grows. */
size_t match_pack_size(match_pack_t *pack);

#endif /* MATCHPACK_H */
