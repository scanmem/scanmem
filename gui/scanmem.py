"""
    scanmem.py: python wrapper for libscanmem
    
    Copyright (C) 2010,2011,2013 Wang Lu <coolwanglu(a)gmail.com>
    Copyright (C) 2018 Sebastian Parschauer <s.parschauer(a)gmx.de>
    Copyright (C) 2020 Andrea Stacchiotti <andreastacchiotti(a)gmail.com>

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""

import ctypes
import os
import re
import sys
import tempfile

import misc

class Scanmem():
    """Wrapper for libscanmem."""
    
    LIBRARY_FUNCS = {
        'sm_init' : (ctypes.c_bool, ),
        'sm_cleanup' : (None, ),
        'sm_set_backend' : (None, ),
        'sm_backend_exec_cmd' : (None, ctypes.c_char_p),
        'sm_get_num_matches' : (ctypes.c_ulong, ),
        'sm_get_version' : (ctypes.c_char_p, ),
        'sm_get_scan_progress' : (ctypes.c_double, ),
        'sm_set_stop_flag' : (None, ctypes.c_bool),
        'sm_process_is_dead' : (ctypes.c_bool, ctypes.c_int32),
        'sm_session_new' : (ctypes.c_void_p, ),
        'sm_session_select' : (ctypes.c_bool, ctypes.c_void_p),
        'sm_session_free' : (ctypes.c_bool, ctypes.c_void_p),
        'sm_set_undo_enabled' : (None, ctypes.c_bool),
        'sm_get_undo_count' : (ctypes.c_size_t, ),
        'sm_undo_scan' : (ctypes.c_bool, ),
        'sm_is_scanned' : (ctypes.c_bool, ),
        'sm_read_scanned_values' : (None, ctypes.c_size_t,
                                    ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_size_t),
                                    ctypes.c_char_p, ctypes.POINTER(ctypes.c_bool)),
        'sm_get_region_read_states' : (ctypes.c_size_t, ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint8))
    }

    def __init__(self, libpath='libscanmem.so'):
        self._lib = ctypes.CDLL(libpath)
        self._init_lib_functions()
        self._lib.sm_set_backend()
        self._lib.sm_init()
        self._lib.sm_set_undo_enabled(True)
        self.send_command('reset')
        self.version = misc.decode(self._lib.sm_get_version())

    def _init_lib_functions(self):
        for k,v in Scanmem.LIBRARY_FUNCS.items():
            f = getattr(self._lib, k)
            f.restype = v[0]
            f.argtypes = v[1:]

    def send_command(self, cmd, get_output = False):
        """
        Execute command using libscanmem.
        This function is NOT thread safe, send only one command at a time.
        
        cmd: command to run
        get_output: if True, return in a string what libscanmem would print to stdout
        """
        if get_output:
            with tempfile.TemporaryFile() as directed_file:
                backup_stdout_fileno = os.dup(sys.stdout.fileno())
                os.dup2(directed_file.fileno(), sys.stdout.fileno())

                self._lib.sm_backend_exec_cmd(ctypes.c_char_p(misc.encode(cmd)))

                os.dup2(backup_stdout_fileno, sys.stdout.fileno())
                os.close(backup_stdout_fileno)
                directed_file.seek(0)
                return directed_file.read()
        else:
            self._lib.sm_backend_exec_cmd(ctypes.c_char_p(misc.encode(cmd)))

    def get_match_count(self):
        return self._lib.sm_get_num_matches()

    def get_scan_progress(self):
        return self._lib.sm_get_scan_progress()

    def set_stop_flag(self, stop_flag):
        """
        Sets the flag to interrupt the current scan at the next opportunity
        """
        self._lib.sm_set_stop_flag(stop_flag)

    def new_session(self):
        """
        Returns a new scan session, with its own matches, scan options and undo history.
        It has to be selected before commands work on it.
        """
        session = self._lib.sm_session_new()
        if session is None:
            raise MemoryError('cannot create a scan session')
        return session

    def select_session(self, session):
        """
        Makes all other functions work on the given session
        """
        if not self._lib.sm_session_select(session):
            raise ValueError('unknown scan session')

    def free_session(self, session):
        """
        Frees a session, which must not be the selected one
        """
        if not self._lib.sm_session_free(session):
            raise ValueError('cannot free this scan session')

    def undo_scan(self):
        """
        Goes back to the matches from before the last scan of the selected session.
        Returns False if there is nothing to undo.
        """
        return self._lib.sm_undo_scan()

    def get_undo_count(self):
        return self._lib.sm_get_undo_count()

    def is_scanned(self):
        """
        Returns False before the first scan of the selected session, also if it was undone
        """
        return self._lib.sm_is_scanned()

    def read_scanned_values(self, locations):
        """
        Returns a list of the bytes that matches had during the last scan of the selected session.
        They are None if not available.

        locations: list of (address, length), in ascending order of the addresses
        """
        count = len(locations)
        lengths = [length for addr, length in locations]
        values = ctypes.create_string_buffer(sum(lengths) + 1)
        found = (ctypes.c_bool * count)()
        self._lib.sm_read_scanned_values(count,
                                         (ctypes.c_uint64 * count)(*(addr for addr, length in locations)),
                                         (ctypes.c_size_t * count)(*lengths), values, found)
        data = values.raw
        result = []
        pos = 0
        for length, is_found in zip(lengths, found):
            result.append(data[pos:pos + length] if is_found else None)
            pos += length
        return result

    def regions(self):
        """
        Returns a list of (start, size, region_type, permissions, filename) of the memory regions
        that the selected session scans. They are only updated by the command `reset`.
        The function executes commands internally; it is NOT thread safe
        """
        list_bytes = self.send_command('lregions', get_output=True)
        line_regex = re.compile(r'^\[ *\d+\] +([\da-f]+), +(\d+) bytes, +(\w+), +[\da-f]+, ([rwx-]{3}), (.*)$')
        regions = []
        # file names can have any encoding
        for line in filter(None, misc.decode(list_bytes, errors='replace').split('\n')):
            start, size, region_type, permissions, filename = line_regex.match(line).groups()
            if filename == 'unassociated':
                filename = ''
            regions.append((int(start, 16), int(size), region_type, permissions, filename))
        return regions

    def scanned_regions(self):
        """
        Returns two lists in the format of regions(): the regions that the first scan of the
        selected session could read, and those that it could not read.
        The function executes commands internally; it is NOT thread safe
        """
        regions = self.regions()
        states = (ctypes.c_uint8 * len(regions))()
        self._lib.sm_get_region_read_states(len(regions), states)
        # the values of region_read_state_t in maps.h
        return ([region for region, state in zip(regions, states) if state == 1],
                [region for region, state in zip(regions, states) if state == 2])

    def exit_cleanup(self):
        """
        Frees resources allocated by libscanmem, should be called before disposing of this instance
        """
        self._lib.sm_cleanup()

    def process_is_dead(self, pid):
        return self._lib.sm_process_is_dead(pid)
    
    def matches(self):
        """
        Returns a generator of (match_id_str, addr_str, off_str, region_type, value, types_str) for each match, all strings.
        The function executes commands internally, it is NOT thread safe
        """
        list_bytes = self.send_command('list', get_output=True)
        lines = filter(None, misc.decode(list_bytes).split('\n'))
        
        line_regex = re.compile(r'^\[ *(\d+)\] +([\da-f]+), +\d+ \+ +([\da-f]+), +(\w+), (.*), +\[([\w ]+)\]$')
        for line in lines:
            yield line_regex.match(line).groups()
        
