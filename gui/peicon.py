"""
    Read the icon of a Windows executable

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

import struct

RT_ICON = 3
RT_GROUP_ICON = 14

# The files belong to other programs, and may be damaged or malicious while we
# may be running as root. So everything that is read from them has a limit.
MAX_SECTIONS = 96
MAX_DIRECTORY_ENTRIES = 4096
MAX_ICON_BYTES = 4 * 1024 * 1024 # 256x256 without compression takes 270 KB


class _PEFile():
    def __init__(self, fh):
        self.fh = fh
        (magic, pe_offset) = struct.unpack('<2s58xI', self.read(0, 64))
        if magic != b'MZ':
            raise ValueError('not an executable')
        (signature, section_count, optional_size) = struct.unpack('<4s2xH12xH2x', self.read(pe_offset, 24))
        if signature != b'PE\0\0' or section_count > MAX_SECTIONS:
            raise ValueError('not a PE file')

        optional = self.read(pe_offset + 24, optional_size)
        # the 64-bit format has wider fields before the data directories
        is_64bit = struct.unpack_from('<H', optional)[0] == 0x20b
        # each has 8 bytes, the resources are the third one
        self.resources = struct.unpack_from('<I', optional, (112 if is_64bit else 96) + 2 * 8)[0]
        if not self.resources:
            raise ValueError('no resources')

        table = self.read(pe_offset + 24 + optional_size, section_count * 40)
        # virtual size, virtual address, raw size, raw offset
        self.sections = [struct.unpack_from('<4I', table, i * 40 + 8) for i in range(section_count)]

    def read(self, offset, size):
        if size > MAX_ICON_BYTES:
            raise ValueError('too large')
        self.fh.seek(offset)
        data = self.fh.read(size)
        if len(data) != size:
            raise ValueError('truncated')
        return data

    # read from an address in memory, which is not the same as the file offset
    def read_virtual(self, address, size):
        for (_vsize, start, raw_size, raw_offset) in self.sections:
            if start <= address and address + size <= start + raw_size:
                return self.read(raw_offset + address - start, size)
        raise ValueError('bad address')

    # list (id, offset) of a resource directory, `offset` is from the first one
    def list_directory(self, offset):
        header = self.read_virtual(self.resources + offset, 16)
        count = sum(struct.unpack_from('<2H', header, 12)) # with a name, with a number
        if count > MAX_DIRECTORY_ENTRIES:
            raise ValueError('too many resources')
        data = self.read_virtual(self.resources + offset + 16, count * 8)
        # the highest bit marks a subdirectory
        return [(name, entry & 0x7fffffff) for (name, entry) in struct.iter_unpack('<2I', data)]

    # read a resource in the first of its languages
    def read_resource(self, offset):
        entry = self.list_directory(offset)[0][1]
        (address, size) = struct.unpack('<2I', self.read_virtual(self.resources + entry, 8))
        return self.read_virtual(address, size)


# Return the icon of the executable that is open as `fh`, as the contents of an
# .ico file with a single image: the smallest one that has at least `size`
# pixels, or else the largest. Return None if there is none.
def read_icon(fh, size):
    try:
        pe = _PEFile(fh)
        types = dict(pe.list_directory(0))
        if RT_ICON not in types or RT_GROUP_ICON not in types:
            return None
        # like Windows, use the first group for the program
        group = pe.read_resource(pe.list_directory(types[RT_GROUP_ICON])[0][1])
        count = struct.unpack_from('<H', group, 4)[0]
        images = [struct.unpack_from('<4B2HIH', group, 6 + i * 14) for i in range(count)]

        # a width of 0 means 256. Prefer more colors in the same size
        def rank(image):
            width = image[0] or 256
            return (width < size, abs(width - size), -image[5])
        best = min(images, key=rank)
        data = pe.read_resource(dict(pe.list_directory(types[RT_ICON]))[best[7]])
    except (OSError, ValueError, KeyError, IndexError, struct.error):
        return None
    # the same fields as in the group, but with a file offset instead of the number
    return struct.pack('<3H4B2H2I', 0, 1, 1, *best[:6], len(data), 22) + data
