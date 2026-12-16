"""
    Disassembler and module lookup for the memory editor of Game Conqueror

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

import bisect
import collections
import ctypes
import os
import platform
import re
import stat
import struct

# Architectures, as the arguments `arch` and `mode` of cs_open()
X86_32 = (3, 1 << 2)
X86_64 = (3, 1 << 3)
ARM = (0, 0)
ARM64 = (1, 0)

ELF_MACHINES = {3: X86_32, 62: X86_64, 40: ARM, 183: ARM64}
PE_MACHINES = {0x14c: X86_32, 0x8664: X86_64, 0x1c4: ARM, 0xaa64: ARM64}
HOST_ARCH = {'x86_64': X86_64, 'i386': X86_32, 'i686': X86_32,
             'aarch64': ARM64, 'armv7l': ARM}.get(platform.machine())

MAX_X86_INSTRUCTION_SIZE = 15
ARM_INSTRUCTION_SIZE = 4

# `arch` is None if it is not supported. `image_size` is 0 if it is not a PE file
Header = collections.namedtuple('Header', 'arch image_size')
Instruction = collections.namedtuple('Instruction', 'address data mnemonic operands')


# The struct cs_insn of capstone 4 and 5. Other versions have another layout.
def _get_insn_type(major_version):
    class Insn(ctypes.Structure):
        _fields_ = [('id', ctypes.c_uint),
                    ('address', ctypes.c_uint64),
                    ('size', ctypes.c_uint16),
                    ('bytes', ctypes.c_uint8 * {4: 16, 5: 24}[major_version]),
                    ('mnemonic', ctypes.c_char * 32),
                    ('op_str', ctypes.c_char * 160),
                    ('detail', ctypes.c_void_p)]
    return Insn


class Disassembler():
    """
    Wrapper for libcapstone, which is optional. Its Python bindings are not needed.
    """
    def __init__(self):
        self._lib = None
        self._handles = {} # architecture -> (handle, buffer for an instruction)
        for major_version in (5, 4):
            try:
                lib = ctypes.CDLL('libcapstone.so.%d' % (major_version,))
            except OSError:
                continue
            insn_pointer = ctypes.POINTER(_get_insn_type(major_version))
            lib.cs_open.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_size_t))
            lib.cs_malloc.restype = insn_pointer
            lib.cs_malloc.argtypes = (ctypes.c_size_t,)
            lib.cs_disasm_iter.restype = ctypes.c_bool
            lib.cs_disasm_iter.argtypes = (ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p),
                                           ctypes.POINTER(ctypes.c_size_t),
                                           ctypes.POINTER(ctypes.c_uint64), insn_pointer)
            self._lib = lib
            break

    def is_available(self):
        return self._lib is not None

    # return None if the architecture is not supported
    def _get_handle(self, arch):
        if arch not in self._handles:
            handle = ctypes.c_size_t()
            if arch is None or self._lib.cs_open(arch[0], arch[1], ctypes.byref(handle)) != 0:
                self._handles[arch] = None
            else:
                self._handles[arch] = (handle, self._lib.cs_malloc(handle))
        return self._handles[arch]

    def disassemble(self, arch, data, address, max_count=None):
        """
        Returns a list of instructions without gaps. Bytes that are not an instruction
        are listed as one with the mnemonic 'db'.
        An instruction that is cut off at the end of `data` is listed like that as well.
        """
        result = []
        handle = self._get_handle(arch) if self._lib else None
        fallback_size = ARM_INSTRUCTION_SIZE if arch in (ARM, ARM64) else 1
        code = ctypes.create_string_buffer(data, len(data))
        start = ctypes.addressof(code)
        pos = 0
        while pos < len(data) and (max_count is None or len(result) < max_count):
            if handle is not None:
                code_pointer = ctypes.c_void_p(start + pos)
                size = ctypes.c_size_t(len(data) - pos)
                next_address = ctypes.c_uint64(address + pos)
                if self._lib.cs_disasm_iter(handle[0], ctypes.byref(code_pointer), ctypes.byref(size),
                                            ctypes.byref(next_address), handle[1]):
                    insn = handle[1].contents
                    result.append(Instruction(address + pos, data[pos:pos + insn.size],
                                              insn.mnemonic.decode(), insn.op_str.decode()))
                    pos += insn.size
                    continue
            raw = data[pos:pos + fallback_size]
            result.append(Instruction(address + pos, raw, 'db', ', '.join('0x%02x' % (i,) for i in raw)))
            pos += len(raw)
        return result

    def disassemble_before(self, arch, data, address, count):
        """
        Returns up to `count` instructions that end right before `address`.
        `data` is the memory before it, ideally get_max_size(count + 1) bytes.

        The instructions of x86 have different sizes, so it is not known where one starts.
        But after a few instructions, a wrong start usually gets back in step.
        """
        skips = range(min(MAX_X86_INSTRUCTION_SIZE + 1, len(data)))
        if arch in (ARM, ARM64):
            skips = [len(data) % ARM_INSTRUCTION_SIZE]
        best = []
        for skip in skips:
            found = self.disassemble(arch, data[skip:], address - len(data) + skip)
            # if the last one is cut off, then this start was wrong
            if found and found[-1].mnemonic != 'db':
                return found[-count:]
            best = best or found
        return best[-count:]

    # the number of bytes that are enough for `count` instructions
    def get_max_size(self, arch, count):
        return count * (ARM_INSTRUCTION_SIZE if arch in (ARM, ARM64) else MAX_X86_INSTRUCTION_SIZE)


# The files belong to other programs, so do not trust anything in them
def read_header(path):
    """
    Returns the Header of an ELF or PE file, or None for any other file
    """
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return None # opening a device or pipe can have side effects
        with open(path, 'rb') as f:
            data = f.read(4096)
        if data[:4] == b'\x7fELF':
            machine = struct.unpack_from('<H' if data[5] == 1 else '>H', data, 18)[0]
            return Header(ELF_MACHINES.get(machine), 0)
        if data[:2] == b'MZ':
            pe_offset = struct.unpack_from('<I', data, 60)[0]
            if data[pe_offset:pe_offset + 4] == b'PE\0\0':
                machine = struct.unpack_from('<H', data, pe_offset + 4)[0]
                image_size = struct.unpack_from('<I', data, pe_offset + 24 + 56)[0]
                return Header(PE_MACHINES.get(machine), image_size)
    except (OSError, IndexError, struct.error):
        pass
    return None


class Module():
    def __init__(self, start, end, path):
        self.start = start
        self.end = end
        self.path = path # as seen by the process
        self.name = os.path.basename(path)


class ModuleMap():
    """
    Finds the file that an address of a process belongs to

    maps: list of memory regions, as read by GameConqueror.read_maps()
    """
    def __init__(self, maps, pid):
        self._root = '/proc/%d/root' % (pid,)
        self._headers = {}
        try:
            self._exe_path = os.readlink('/proc/%d/exe' % (pid,))
        except OSError:
            self._exe_path = ''

        self._modules = []
        for region in maps:
            path = region['pathname'].rstrip('\n')
            if not path.startswith('/'):
                continue
            last = self._modules[-1] if self._modules else None
            if (last is not None and last.path == path
                    and (int(region['offset'], 16) != 0 or region['start_addr'] == last.end)):
                last.end = region['end_addr']
            else:
                self._modules.append(Module(region['start_addr'], region['end_addr'], path))
        self._starts = [module.start for module in self._modules]

        # Wine and Proton run the program from their own executable
        self.main = None
        for module in self._modules:
            if module.name.lower().endswith('.exe'):
                self.main = module
                break
            if self.main is None and module.path == self._exe_path:
                self.main = module

    def _get_header(self, path):
        if path not in self._headers:
            self._headers[path] = read_header(self._root + path)
        return self._headers[path]

    # return None if the address does not belong to a file
    def find(self, address):
        i = bisect.bisect_right(self._starts, address) - 1
        if i < 0:
            return None
        module = self._modules[i]
        if address >= module.end:
            # Wine copies most sections of a program into memory without a file
            header = self._get_header(module.path)
            if header is None or address >= module.start + header.image_size:
                return None
        return module

    # return None if it is not supported
    def get_arch(self, address):
        module = self.find(address)
        header = self._get_header(module.path) if module else None
        if header is None and self.main is not None: # e.g. code that was generated by a JIT compiler
            header = self._get_header(self.main.path)
            if header is not None and header.arch == X86_32 and address >= 1 << 32:
                return X86_64
        return header.arch if header else HOST_ARCH

    # format an address like Cheat Engine does, e.g. 'game.exe+1A2B'
    def format(self, address):
        module = self.find(address)
        if module is None:
            return '%X' % (address,)
        return '%s+%X' % (module.name, address - module.start)


# Return an operand string of capstone as a list of (text, kind), and a comment.
# `kind` is 'register', 'number', 'symbol', or None for other text.
REGEX_TOKEN = re.compile(r'\[rip ([+-]) (0x[0-9a-f]+|\d+)\]|(0x[0-9a-f]+|\b\d+\b)|([a-z_][a-z_0-9]*)|([\[\]])')
SIZE_WORDS = {'byte', 'word', 'dword', 'fword', 'qword', 'tbyte', 'xword', 'xmmword', 'ymmword', 'zmmword', 'ptr'}

def annotate(instruction, modules):
    tokens = []
    comments = []
    text = instruction.operands
    pos = 0
    in_brackets = False
    for match in REGEX_TOKEN.finditer(text):
        tokens.append((text[pos:match.start()], None))
        pos = match.end()
        sign, displacement, number, word, bracket = match.groups()
        if sign:
            # relative to the next instruction
            address = (instruction.address + len(instruction.data)
                       + int(displacement, 0) * (1 if sign == '+' else -1)) % (1 << 64)
            tokens += [('[', None), (modules.format(address), 'symbol'), (']', None)]
        elif number:
            value = int(number, 0)
            if value >= 0x1000 and modules.find(value) is not None:
                tokens.append((modules.format(value), 'symbol'))
            else:
                tokens.append(('%X' % (value,), 'number'))
                if not in_brackets and instruction.mnemonic != 'db':
                    negative = text[:match.start()].endswith('-')
                    comments.append('%s%d' % ('-' if negative else '', value))
        elif word:
            tokens.append((word, None if word in SIZE_WORDS else 'register'))
        else:
            in_brackets = (bracket == '[')
            tokens.append((bracket, None))
    tokens.append((text[pos:], None))
    return [token for token in tokens if token[0]], ', '.join(comments)
