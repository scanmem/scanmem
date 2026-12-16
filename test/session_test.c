/*
    Test the scan sessions and the scan undo of libscanmem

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

/* The scanned process is a child of this one, so that no root is needed even
 * if ptrace_scope is 1. It shares no memory with this process: its values are
 * changed with the `write` command, like a user would do. */

#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

#include "scanmem.h"

#define CHECK(cond) \
    do { \
        if (!(cond)) { \
            fprintf(stderr, "FAILED at line %d: %s\n", __LINE__, #cond); \
            if (child > 0) kill(child, SIGKILL); \
            exit(1); \
        } \
    } while (0)

#define NUM_VALUES 64

/* Computed at runtime, so that the executable does not contain the values
 * themselves, which a scan would find as well */
static volatile int32_t int_seed = 1234567890;
static volatile float float_seed = 54320.125f;
#define INT_VALUE (int_seed + 1)
#define FLOAT_VALUE (float_seed + 1)

/* Global, so that they are in .data, which is part of the default regions */
static volatile int32_t int_values[NUM_VALUES] = { 1 };
static volatile float float_values[NUM_VALUES] = { 1 };

/* Enough for matches that are compressed when they are kept for undo. Only the
 * child fills it, partly with noise. */
#define NUM_LARGE (2 << 20)
static volatile uint8_t large_values[NUM_LARGE] = { 1 };

/* Listed as readable memory, but its file is empty, so reading it fails */
static void *unreadable;
#define UNREADABLE_SIZE 65536ul

static pid_t child = -1;

static void command(const char *cmd)
{
    sm_backend_exec_cmd(cmd);
}

/* Set up the active session for its first scan. The scope is limited to the
 * heap and the executable, because AddressSanitizer reserves
 * terabytes of other memory in the child. */
static void prepare_session(const char *data_type)
{
    char cmd[100];
    snprintf(cmd, sizeof(cmd), "option scan_data_type %s", data_type);
    command(cmd);
    command("option region_scan_level 1");
    command("reset");

    /* registers saved on the stack may hold copies of the test values */
    for (element_t *np = sm_globals.regions->head; np; np = np->next) {
        const region_t *region = np->data;
        if (region->type == REGION_TYPE_STACK) {
            snprintf(cmd, sizeof(cmd), "dregion %u", region->id);
            command(cmd);
            break;
        }
    }
}

static void set_int(int idx, int32_t value)
{
    char cmd[100];
    snprintf(cmd, sizeof(cmd), "write int32 %lx %d",
             (unsigned long)&int_values[idx], value);
    command(cmd);
}

static void scan_int(int32_t value)
{
    char cmd[100];
    snprintf(cmd, sizeof(cmd), "%d", value);
    command(cmd);
}

/* A checksum over the addresses, flags and old values of all matches */
static uint64_t matches_hash(void)
{
    const matches_and_old_values_swath *swath;
    uint64_t hash = 14695981039346656037u;

    if (sm_globals.matches == NULL)
        return 0;

    for (swath = sm_globals.matches->swaths; swath->first_byte_in_child;
         swath = (const void *)&swath->data[swath->number_of_bytes]) {
        for (size_t i = 0; i < swath->number_of_bytes; i++) {
            uint64_t parts[] = { (uintptr_t)swath->first_byte_in_child + i,
                                 swath->data[i].old_value,
                                 swath->data[i].match_info };
            for (size_t j = 0; j < 3; j++)
                hash = (hash ^ parts[j]) * 1099511628211u;
        }
    }
    return hash;
}

static void start_child(void)
{
    int ready[2];
    char c = 0;

    CHECK(pipe(ready) == 0);
    child = fork();
    CHECK(child != -1);

    if (child == 0) {
        for (int i = 0; i < NUM_VALUES; i++) {
            int_values[i] = INT_VALUE;
            float_values[i] = FLOAT_VALUE;
        }
        uint32_t noise = 1;
        for (int i = 0; i < NUM_LARGE; i++) {
            noise = noise * 1664525 + 1013904223;
            large_values[i] = i < NUM_LARGE / 2 ? noise >> 24 : i / 1000;
        }
        if (write(ready[1], &c, 1) != 1)
            _exit(1);
        while (true)
            pause();
    }

    CHECK(read(ready[0], &c, 1) == 1);
    close(ready[0]);
    close(ready[1]);
}

static void select_child(void)
{
    char cmd[100];
    snprintf(cmd, sizeof(cmd), "pid %d", child);
    command(cmd);
    CHECK(sm_globals.target == child);
}

static void test_sessions(void)
{
    sm_session_t *ints = sm_session_new();
    sm_session_t *floats = sm_session_new();
    unsigned long num_floats;
    uint64_t floats_hash;

    CHECK(ints && floats);

    /* two sessions with different data types */
    CHECK(sm_session_select(ints));
    CHECK(!sm_is_scanned());
    prepare_session("int32");
    scan_int(INT_VALUE);
    CHECK(sm_is_scanned());
    CHECK(sm_get_num_matches() == NUM_VALUES);

    CHECK(sm_session_select(floats));
    CHECK(!sm_is_scanned());
    CHECK(sm_get_num_matches() == 0);
    CHECK(sm_get_scan_progress() == 0);
    prepare_session("float32");
    command("54321.125");
    num_floats = sm_get_num_matches();
    floats_hash = matches_hash();
    CHECK(num_floats == NUM_VALUES);

    /* a next scan in one leaves the other unchanged */
    CHECK(sm_session_select(ints));
    CHECK(sm_get_num_matches() == NUM_VALUES);
    CHECK(sm_globals.options.scan_data_type == INTEGER32);
    set_int(3, 99);
    scan_int(99);
    CHECK(sm_get_num_matches() == 1);

    CHECK(sm_session_select(floats));
    CHECK(sm_get_num_matches() == num_floats);
    CHECK(matches_hash() == floats_hash);
    CHECK(sm_globals.options.scan_data_type == FLOAT32);

    /* the default session has not been touched either */
    CHECK(sm_session_select(NULL));
    CHECK(!sm_is_scanned());
    CHECK(sm_globals.options.scan_data_type == ANYINTEGER);

    /* only an inactive session can be freed, and not the default one */
    CHECK(!sm_session_free(NULL));
    CHECK(sm_session_select(ints));
    CHECK(!sm_session_free(ints));
    CHECK(sm_get_num_matches() == 1);
    CHECK(sm_session_free(floats));
    CHECK(!sm_session_select(floats));
    CHECK(sm_session_select(NULL));
    CHECK(sm_session_free(ints));

    set_int(3, INT_VALUE);
}

/* the number of bytes in the regions, which must be inside of the range */
static unsigned long regions_size(unsigned long start, unsigned long stop)
{
    unsigned long size = 0;

    for (element_t *np = sm_globals.regions->head; np; np = np->next) {
        const region_t *region = np->data;
        CHECK((unsigned long)region->start >= start);
        CHECK((unsigned long)region->start + region->size - 1 <= stop);
        size += region->size;
    }
    return size;
}

static void set_range(unsigned long start, unsigned long stop)
{
    char cmd[100];
    snprintf(cmd, sizeof(cmd), "option region_scan_start %lx", start);
    command(cmd);
    snprintf(cmd, sizeof(cmd), "option region_scan_stop 0x%lx", stop);
    command(cmd);
}

static void test_address_range(void)
{
    sm_session_t *session = sm_session_new();
    /* the last byte of a value, and not the one after it, is the last address */
    unsigned long start = (unsigned long)&int_values[10];
    unsigned long stop = (unsigned long)&int_values[20] - 1;
    unsigned long full_size;

    CHECK(session && sm_session_select(session));
    prepare_session("int32");
    full_size = regions_size(0, -1ul);

    /* both ends are inside of a region */
    set_range(start, stop);
    prepare_session("int32");
    CHECK(regions_size(start, stop) == stop - start + 1);
    scan_int(INT_VALUE);
    CHECK(sm_get_num_matches() == 10);
    scan_int(INT_VALUE);
    CHECK(sm_get_num_matches() == 10);

    /* values that are only partly in the range are not found */
    set_range(start + 1, stop - 1);
    prepare_session("int32");
    scan_int(INT_VALUE);
    CHECK(sm_get_num_matches() == 8);

    /* a single byte, a range without memory, and a reversed one */
    set_range(start, start);
    command("reset");
    CHECK(regions_size(start, start) == 1);
    set_range(0, 1);
    command("reset");
    CHECK(sm_globals.regions->size == 0);
    set_range(stop, start);
    command("reset");
    CHECK(sm_globals.regions->size == 0);

    /* bad values change nothing */
    set_range(start, stop);
    command("option region_scan_start -1");
    command("option region_scan_start xyz");
    command("option region_scan_stop 12z");
    command("option region_scan_stop 11111111111111111");
    CHECK(sm_globals.options.region_scan_start == start);
    CHECK(sm_globals.options.region_scan_stop == stop);

    /* the range belongs to the session */
    CHECK(sm_session_select(NULL));
    CHECK(sm_globals.options.region_scan_start == 0);
    CHECK(sm_globals.options.region_scan_stop == -1ul);
    CHECK(sm_session_select(session));
    CHECK(sm_globals.options.region_scan_start == start);

    set_range(0, -1ul);
    prepare_session("int32");
    CHECK(regions_size(0, -1ul) == full_size);

    CHECK(sm_session_select(NULL));
    CHECK(sm_session_free(session));
}

static void test_region_read_states(void)
{
    sm_session_t *session = sm_session_new();
    unsigned long start = (unsigned long)unreadable;
    uint8_t states[2] = { 99, 99 };

    CHECK(session && sm_session_select(session));
    command("option region_scan_level 3");
    set_range(start, start + UNREADABLE_SIZE - 1);
    command("reset");
    CHECK(sm_get_region_read_states(0, NULL) == 1);
    CHECK(sm_get_region_read_states(2, states) == 1);
    CHECK(states[0] == REGION_NOT_READ);
    CHECK(states[1] == 99);
    scan_int(INT_VALUE);
    sm_get_region_read_states(1, states);
    CHECK(states[0] == REGION_READ_FAILED);

    /* the result is kept until the regions are listed again */
    CHECK(sm_session_select(NULL));
    CHECK(sm_session_select(session));
    sm_get_region_read_states(1, states);
    CHECK(states[0] == REGION_READ_FAILED);
    command("reset");
    sm_get_region_read_states(1, states);
    CHECK(states[0] == REGION_NOT_READ);

    start = (unsigned long)int_values;
    set_range(start, start + sizeof(int_values) - 1);
    command("reset");
    scan_int(INT_VALUE);
    CHECK(sm_get_region_read_states(1, states) == 1);
    CHECK(states[0] == REGION_READ_OK);

    CHECK(sm_session_select(NULL));
    CHECK(sm_session_free(session));
}

static void test_undo_off(void)
{
    sm_session_t *session = sm_session_new();

    CHECK(session && sm_session_select(session));
    prepare_session("int32");
    scan_int(INT_VALUE);
    scan_int(INT_VALUE);
    CHECK(sm_get_num_matches() == NUM_VALUES);
    CHECK(sm_get_undo_count() == 0);
    CHECK(!sm_undo_scan());
    CHECK(sm_get_num_matches() == NUM_VALUES);

    CHECK(sm_session_select(NULL));
    CHECK(sm_session_free(session));
}

static void test_undo(void)
{
    sm_session_t *session = sm_session_new();
    sm_session_t *other = sm_session_new();
    unsigned long counts[5];
    uint64_t hashes[5];
    pid_t target;

    sm_set_undo_enabled(true);

    CHECK(other && sm_session_select(other));
    prepare_session("int32");
    scan_int(INT_VALUE);
    CHECK(sm_get_undo_count() == 1);

    CHECK(session && sm_session_select(session));
    CHECK(sm_get_undo_count() == 0);
    CHECK(!sm_undo_scan());
    prepare_session("int32");

    /* Each scan stores other values. The counts include a snapshot, and go
     * down to one match. */
    for (int i = 0; i < 5; i++) {
        counts[i] = sm_get_num_matches();
        hashes[i] = matches_hash();
        CHECK(sm_get_undo_count() == (size_t)i);

        if (i == 0) {
            command("snapshot");
            CHECK(sm_get_num_matches() > NUM_VALUES);
        } else if (i == 1) {
            scan_int(INT_VALUE);
            CHECK(sm_get_num_matches() == NUM_VALUES);
        } else if (i == 2) {
            for (int j = 0; j < 10; j++)
                set_int(j, 1000 + j);
            command("!=");
            CHECK(sm_get_num_matches() == 10);
        } else if (i == 3) {
            /* same matches, but new values */
            for (int j = 0; j < 10; j++)
                set_int(j, 2000 + j);
            command("update");
            CHECK(sm_get_num_matches() == 10);
            CHECK(matches_hash() != hashes[3]);
        } else {
            scan_int(2004);
            CHECK(sm_get_num_matches() == 1);
        }
    }
    CHECK(sm_get_undo_count() == 5);

    /* undo in one session leaves the other unchanged */
    CHECK(sm_session_select(other));
    CHECK(sm_get_undo_count() == 1);
    CHECK(sm_undo_scan());
    CHECK(!sm_is_scanned());
    CHECK(sm_session_select(session));
    CHECK(sm_get_undo_count() == 5);
    CHECK(sm_get_num_matches() == 1);

    /* several undos in a row, until the session is unscanned */
    for (int i = 4; i >= 0; i--) {
        CHECK(sm_undo_scan());
        CHECK(sm_get_undo_count() == (size_t)i);
        CHECK(sm_get_num_matches() == counts[i]);
        CHECK(matches_hash() == hashes[i]);
        CHECK(sm_is_scanned() == (i > 0));
        CHECK(sm_get_scan_progress() == (i > 0 ? 1.0 : 0.0));
    }
    CHECK(!sm_undo_scan());

    /* the restored old values are the ones to compare against */
    for (int j = 0; j < 10; j++)
        set_int(j, INT_VALUE);
    scan_int(INT_VALUE);
    CHECK(sm_get_num_matches() == NUM_VALUES);
    set_int(5, INT_VALUE + 1);
    command("update");
    CHECK(sm_undo_scan());
    command("+");
    CHECK(sm_get_num_matches() == 1);
    CHECK(sm_undo_scan());
    set_int(5, INT_VALUE);

    /* a next scan that finds nothing */
    hashes[0] = matches_hash();
    scan_int(987654321);
    CHECK(sm_is_scanned());
    CHECK(sm_get_num_matches() == 0);
    CHECK(sm_undo_scan());
    CHECK(sm_get_num_matches() == NUM_VALUES);
    CHECK(matches_hash() == hashes[0]);

    /* deleted matches come back with the scan before them */
    scan_int(INT_VALUE);
    command("delete 0..9");
    CHECK(sm_get_num_matches() == NUM_VALUES - 10);
    CHECK(sm_get_undo_count() == 2);
    CHECK(sm_undo_scan());
    CHECK(sm_get_num_matches() == NUM_VALUES);
    CHECK(matches_hash() == hashes[0]);

    /* a scan that cannot attach changes nothing. This process can never
     * attach to itself. */
    target = sm_globals.target;
    sm_globals.target = getpid();
    scan_int(INT_VALUE);
    sm_globals.target = target;
    CHECK(sm_get_num_matches() == NUM_VALUES);
    CHECK(matches_hash() == hashes[0]);
    CHECK(sm_get_undo_count() == 1);

    /* reset only clears its own history */
    CHECK(sm_session_select(other));
    scan_int(INT_VALUE);
    scan_int(INT_VALUE);
    CHECK(sm_get_undo_count() == 2);
    CHECK(sm_session_select(session));
    command("reset");
    CHECK(!sm_is_scanned());
    CHECK(sm_get_undo_count() == 0);
    CHECK(sm_session_select(other));
    CHECK(sm_get_undo_count() == 2);

    /* removing a region and taking a new snapshot also clear it */
    command("dregion 0");
    CHECK(sm_get_undo_count() == 0);
    prepare_session("int32");
    command("snapshot");
    command("snapshot");
    CHECK(sm_get_undo_count() == 1);
    CHECK(sm_undo_scan());
    CHECK(!sm_is_scanned());

    /* turning undo off drops what was recorded */
    scan_int(INT_VALUE);
    CHECK(sm_get_undo_count() == 1);
    sm_set_undo_enabled(false);
    CHECK(sm_get_undo_count() == 0);
    sm_set_undo_enabled(true);

    /* Leave both sessions with matches and history, one of them inactive:
     * sm_cleanup() has to free them, which AddressSanitizer checks */
    scan_int(INT_VALUE);
    CHECK(sm_session_select(session));
    scan_int(INT_VALUE);
    CHECK(sm_get_undo_count() == 1);
}

/* Large matches, which are compressed in the background if LZ4 is available */
static void test_undo_large(void)
{
    sm_session_t *session = sm_session_new();
    unsigned long counts[5];
    uint64_t hashes[5];

    CHECK(session && sm_session_select(session));
    prepare_session("number");

    /* twice, the second time after everything was undone */
    for (int round = 0; round < 2; round++) {
        for (int i = 0; i < 5; i++) {
            counts[i] = sm_get_num_matches();
            hashes[i] = matches_hash();

            if (i == 0) {
                command("snapshot");
                CHECK(sm_get_num_matches() > NUM_LARGE);
            } else if (i == 1) {
                /* keeps nearly all matches */
                command("=");
                CHECK(sm_get_num_matches() > NUM_LARGE);
            } else if (i == 2) {
                /* new values in the restored matches */
                set_int(0, 100 + round);
                command("update");
                CHECK(matches_hash() != hashes[2]);
            } else if (i == 3) {
                /* keeps some */
                command("> 100");
                CHECK(sm_get_num_matches() < counts[3]);
                CHECK(sm_get_num_matches() > NUM_LARGE / 10);
            } else {
                /* keeps none */
                command("!=");
            }
            CHECK(sm_get_undo_count() == (size_t)i + 1);
        }

        for (int i = 4; i >= 0; i--) {
            CHECK(sm_undo_scan());
            CHECK(sm_get_num_matches() == counts[i]);
            CHECK(matches_hash() == hashes[i]);
        }
        CHECK(!sm_undo_scan());
    }

    /* restored matches can be scanned and changed like others */
    command("snapshot");
    command("=");
    CHECK(sm_undo_scan());
    counts[0] = sm_get_num_matches();
    command("delete 0..9");
    CHECK(sm_get_num_matches() == counts[0] - 10);
    command("=");
    CHECK(sm_get_num_matches() > NUM_LARGE);

    /* leave the compressed matches to sm_cleanup() */
    CHECK(sm_get_undo_count() == 2);
}

/* read int_values[idx] as it was during the last scan, -1 if not available */
static int32_t scanned_int(int idx)
{
    const uint64_t address = (uintptr_t)&int_values[idx];
    const size_t length = sizeof(int32_t);
    int32_t value;
    bool found;

    sm_read_scanned_values(1, &address, &length, (uint8_t *)&value, &found);
    return found ? value : -1;
}

static void test_scanned_values(void)
{
    sm_session_t *session = sm_session_new();
    const uint64_t addresses[] = { 1, (uintptr_t)&int_values[2], (uintptr_t)&int_values[2] + 1,
                                   (uintptr_t)&int_values[5], UINT64_MAX };
    const size_t lengths[] = { 4, 4, 2, 4, 4 };
    uint8_t values[18];
    bool found[5];
    int32_t value = 3002;

    CHECK(session && sm_session_select(session));
    prepare_session("int32");
    for (int i = 0; i < 10; i++)
        set_int(i, 3000 + i);
    CHECK(scanned_int(5) == -1);

    command("snapshot");
    for (int i = 0; i < 10; i++)
        set_int(i, 4000 + i);
    CHECK(scanned_int(5) == 3005);

    /* several at once, some of them not there or overlapping */
    sm_read_scanned_values(5, addresses, lengths, values, found);
    CHECK(!found[0] && found[1] && found[2] && found[3] && !found[4]);
    CHECK(memcmp(values + 4, &value, 4) == 0);
    CHECK(memcmp(values + 8, (uint8_t *)&value + 1, 2) == 0);
    value = 3005;
    CHECK(memcmp(values + 10, &value, 4) == 0);

    command("!=");
    CHECK(scanned_int(5) == 4005);
    scan_int(4005);
    CHECK(sm_get_num_matches() == 1);
    CHECK(scanned_int(5) == 4005);
    CHECK(scanned_int(60) == -1);

    /* undo all scans */
    CHECK(sm_undo_scan() && sm_undo_scan());
    CHECK(scanned_int(5) == 3005);
    CHECK(sm_undo_scan());
    CHECK(scanned_int(5) == -1);

    for (int i = 0; i < 10; i++)
        set_int(i, INT_VALUE);
    CHECK(sm_session_select(NULL));
    CHECK(sm_session_free(session));
}

/* Most of a snapshot is stored in large pieces, so look at every byte of one */
static void test_snapshot(void)
{
    const char *data_types[] = { "number", "int64", "bytearray" };
    const unsigned long start = (unsigned long)large_values + 3;
    const size_t size = NUM_LARGE - 8;
    sm_session_t *session = sm_session_new();

    CHECK(session && sm_session_select(session));
    for (int type = 0; type < 3; type++) {
        const matches_and_old_values_swath *swath;
        size_t num_matches = 0;
        uint32_t noise = 1;

        set_range(start, start + size - 1);
        prepare_session(data_types[type]);
        command("snapshot");
        CHECK(sm_globals.matches);
        swath = sm_globals.matches->swaths;
        CHECK((unsigned long)swath->first_byte_in_child == start);
        CHECK(swath->number_of_bytes == size);

        for (size_t i = 0; i < size + 3; i++) {
            /* the same as in start_child() */
            noise = noise * 1664525 + 1013904223;
            if (i < 3)
                continue;

            uint8_t value = i < NUM_LARGE / 2 ? noise >> 24 : i / 1000;
            size_t left = size + 3 - i;
            match_flags flags;

            if (type == 2)
                flags = left < UINT16_MAX ? left : UINT16_MAX;
            else if (left >= 8)
                flags = type == 0 ? flags_all : flags_i64b;
            else if (type == 1)
                flags = flags_empty;
            else
                flags = flags_i8b | (left >= 2 ? flags_i16b : 0) |
                        (left >= 4 ? flags_i32b | flag_f32b : 0);

            CHECK(swath->data[i - 3].old_value == value);
            CHECK(swath->data[i - 3].match_info == flags);
            num_matches += flags != flags_empty;
        }
        CHECK(sm_get_num_matches() == num_matches);
    }
    CHECK(sm_session_select(NULL));
    CHECK(sm_session_free(session));
}

int main(void)
{
    FILE *file = tmpfile();

    CHECK(file);
    unreadable = mmap(NULL, UNREADABLE_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fileno(file), 0);
    CHECK(unreadable != MAP_FAILED);
    start_child();

    sm_set_backend();
    CHECK(sm_init());
    select_child();

    test_sessions();
    test_address_range();
    test_region_read_states();
    test_undo_off();
    test_undo();
    test_scanned_values();
    test_undo_large();
    test_snapshot();

    sm_cleanup();

    kill(child, SIGKILL);
    waitpid(child, NULL, 0);
    return 0;
}
