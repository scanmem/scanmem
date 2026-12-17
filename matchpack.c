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

#ifndef _GNU_SOURCE
#define _GNU_SOURCE     /* for madvise() */
#endif

#include "config.h"

#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "common.h"
#include "matchpack.h"

#if HAVE_LZ4

#include <lz4.h>
#include <pthread.h>
#include <signal.h>
#include <sys/mman.h>
#include <unistd.h>

/* The array is compressed in blocks of this size */
#define BLOCK_BYTES ((size_t)1 << 20)

/* Smaller arrays are not worth a thread */
#define MIN_ARRAY_BYTES BLOCK_BYTES

/* A scan can read the array several times faster than one thread compresses it.
   With this many it seldom has to wait for them. */
#define MAX_THREADS 4

struct match_pack {
    /* Blocks that do not get smaller stay in here. NULL if there are none. */
    matches_and_old_values_array *array;
    size_t array_bytes;

    size_t num_blocks;
    int *block_bytes;           /* compressed sizes, 0 for a block still in `array` */
    char **block_data;          /* the compressed blocks, NULL for one still in `array` */

    pthread_t threads[MAX_THREADS];
    size_t num_threads;
    pthread_mutex_t mutex;      /* protects the fields below */
    pthread_cond_t advanced;
    size_t next_block;          /* the first one that no thread has taken yet */
    size_t done_bytes;          /* how much of the array will not be read any more */
    size_t data_bytes;
    size_t kept_bytes;          /* size of the blocks that have to stay in `array` */
};

static size_t block_length(const match_pack_t *pack, size_t block)
{
    return MIN(BLOCK_BYTES, pack->array_bytes - block * BLOCK_BYTES);
}

/* Give the memory of the pages that are entirely in this range back to the system */
static void release_pages(char *start, size_t length)
{
    const uintptr_t page_mask = (uintptr_t)sysconf(_SC_PAGESIZE) - 1;
    uintptr_t first = ((uintptr_t)start + page_mask) & ~page_mask;
    uintptr_t end = ((uintptr_t)start + length) & ~page_mask;

    /* if this fails, the memory is freed together with the array */
    if (end > first)
        (void) madvise((void *)first, end - first, MADV_DONTNEED);
}

/* Returns the compressed size, or 0 if the block has to stay as it is.
   `buffer` has room for a whole block. */
static int compress_block(match_pack_t *pack, size_t i, const char *block,
                          size_t length, char *buffer)
{
    /* it has to get smaller */
    int bytes = LZ4_compress_default(block, buffer, length, length - 1);

    if (bytes <= 0 || (pack->block_data[i] = malloc(bytes)) == NULL)
        return 0;

    memcpy(pack->block_data[i], buffer, bytes);
    return bytes;
}

static void *compress_thread(void *arg)
{
    match_pack_t *pack = arg;
    char *buffer = malloc(BLOCK_BYTES);

    pthread_mutex_lock(&pack->mutex);
    while (pack->next_block < pack->num_blocks) {
        /* no other thread touches this block from now on */
        const size_t i = pack->next_block++;
        const size_t length = block_length(pack, i);
        char *block = (char *)pack->array + i * BLOCK_BYTES;

        while (pack->done_bytes < i * BLOCK_BYTES + length)
            pthread_cond_wait(&pack->advanced, &pack->mutex);
        pthread_mutex_unlock(&pack->mutex);

        if (buffer)
            pack->block_bytes[i] = compress_block(pack, i, block, length, buffer);

        if (pack->block_bytes[i] > 0)
            release_pages(block, length);

        pthread_mutex_lock(&pack->mutex);
        if (pack->block_bytes[i] > 0)
            pack->data_bytes += pack->block_bytes[i];
        else
            pack->kept_bytes += length;
    }
    pthread_mutex_unlock(&pack->mutex);

    free(buffer);
    return NULL;
}

/* One CPU is left for the scan itself */
static size_t choose_num_threads(const match_pack_t *pack)
{
    const long num_cpus = sysconf(_SC_NPROCESSORS_ONLN);
    const size_t num_threads = num_cpus > 2 ? MIN(num_cpus - 1, MAX_THREADS) : 1;

    return MIN(num_threads, pack->num_blocks);
}

/* free everything but the array */
static void free_pack_only(match_pack_t *pack)
{
    pthread_cond_destroy(&pack->advanced);
    pthread_mutex_destroy(&pack->mutex);
    for (size_t i = 0; i < pack->num_blocks; i++)
        free(pack->block_data[i]);
    free(pack->block_data);
    free(pack->block_bytes);
    free(pack);
}

match_pack_t *match_pack_start(matches_and_old_values_array *array)
{
    match_pack_t *pack;
    sigset_t all_signals, old_signals;
    size_t num_threads;

    if (array->bytes_allocated < MIN_ARRAY_BYTES)
        return NULL;

    if ((pack = calloc(1, sizeof(*pack))) == NULL)
        return NULL;

    pack->array = array;
    pack->array_bytes = array->bytes_allocated;
    pack->num_blocks = (pack->array_bytes + BLOCK_BYTES - 1) / BLOCK_BYTES;
    pack->block_bytes = calloc(pack->num_blocks, sizeof(*pack->block_bytes));
    pack->block_data = calloc(pack->num_blocks, sizeof(*pack->block_data));
    if (pack->block_bytes == NULL || pack->block_data == NULL) {
        free(pack->block_bytes);
        free(pack->block_data);
        free(pack);
        return NULL;
    }
    pthread_mutex_init(&pack->mutex, NULL);
    pthread_cond_init(&pack->advanced, NULL);

    /* the new threads inherit the mask: signals are for the threads of the front-end */
    sigfillset(&all_signals);
    pthread_sigmask(SIG_SETMASK, &all_signals, &old_signals);
    num_threads = choose_num_threads(pack);
    while (pack->num_threads < num_threads &&
           pthread_create(&pack->threads[pack->num_threads], NULL, compress_thread, pack) == 0)
        pack->num_threads++;
    pthread_sigmask(SIG_SETMASK, &old_signals, NULL);

    /* fewer threads than planned are enough */
    if (pack->num_threads == 0) {
        free_pack_only(pack);
        return NULL;
    }
    return pack;
}

static void set_done_bytes(match_pack_t *pack, size_t done_bytes)
{
    pthread_mutex_lock(&pack->mutex);
    pack->done_bytes = done_bytes;
    pthread_cond_broadcast(&pack->advanced);
    pthread_mutex_unlock(&pack->mutex);
}

void match_pack_advance(match_pack_t *pack, const void *position)
{
    set_done_bytes(pack, (const char *)position - (const char *)pack->array);
}

void match_pack_finish(match_pack_t *pack)
{
    set_done_bytes(pack, pack->array_bytes);
    for (size_t i = 0; i < pack->num_threads; i++)
        pthread_join(pack->threads[i], NULL);

    if (pack->kept_bytes == 0) {
        free(pack->array);
        pack->array = NULL;
    }
}

matches_and_old_values_array *
match_pack_restore(match_pack_t *pack, matches_and_old_values_array **replaced)
{
    matches_and_old_values_array *array = pack->array;
    char *block;

    /* the memory of the compressed blocks was released, but they still have
       their place in the old array, if that is still there */
    if (array == NULL && (array = malloc(pack->array_bytes)) == NULL)
        return NULL;

    free(*replaced);
    *replaced = NULL;

    block = (char *)array;
    for (size_t i = 0; i < pack->num_blocks; i++) {
        size_t length = block_length(pack, i);

        if (pack->block_bytes[i] > 0) {
            int restored = LZ4_decompress_safe(pack->block_data[i], block, pack->block_bytes[i], length);

            /* our own data is always valid */
            assert(restored == (int)length);
            (void) restored;
        }
        block += length;
    }

    free_pack_only(pack);
    return array;
}

void match_pack_free(match_pack_t *pack)
{
    free(pack->array);
    free_pack_only(pack);
}

size_t match_pack_size(match_pack_t *pack)
{
    size_t size;

    pthread_mutex_lock(&pack->mutex);
    size = pack->data_bytes + pack->kept_bytes;
    pthread_mutex_unlock(&pack->mutex);

    return size;
}

#else /* !HAVE_LZ4: there are never any packs */

match_pack_t *match_pack_start(matches_and_old_values_array *array)
{
    (void) array;
    return NULL;
}

void match_pack_advance(match_pack_t *pack, const void *position)
{
    (void) pack;
    (void) position;
}

void match_pack_finish(match_pack_t *pack)
{
    (void) pack;
}

matches_and_old_values_array *
match_pack_restore(match_pack_t *pack, matches_and_old_values_array **replaced)
{
    (void) pack;
    (void) replaced;
    return NULL;
}

void match_pack_free(match_pack_t *pack)
{
    (void) pack;
}

size_t match_pack_size(match_pack_t *pack)
{
    (void) pack;
    return 0;
}

#endif /* HAVE_LZ4 */
