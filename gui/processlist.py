"""
    List the running processes, and find the applications they belong to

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

import os
import pwd
import re
import stat
import time

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk
from gi.repository import GdkPixbuf
from gi.repository import GLib

import peicon

OWN_DESKTOP_ID = 'org.scanmem.gameconqueror'
FALLBACK_ICON = 'application-x-executable'
# processes can change their name and parent while they start
NEW_PROCESS_SECONDS = 3

# these run a script, so the script tells what the program is
SCRIPT_RUNNERS = re.compile(r'(python|perl|ruby|lua|node|gjs|mono)[\d.]*(-sgen)?$')
# these run or start something else, so their name tells nothing
WRAPPERS = re.compile(r'(sh|bash|dash|zsh|fish|ksh|env|sudo|pkexec|flatpak|snap|xdg-open|gtk-launch|'
                      r'bwrap|srt-bwrap|xdg-dbus-proxy|dbus-run-session|wine.*|umu-run|java|electron[\d.]*)$')

# programs of the distribution, others in there are only found by their desktop entry
SYSTEM_DIRS = re.compile(r'/(usr|bin|sbin|lib|lib32|lib64|opt|app|snap|nix|etc|var|dev|proc|sys|boot|run(?!/media/))/')

WINDOWS_EXE = re.compile(r'\.exe$', re.IGNORECASE)
WINDOWS_SYSTEM_DIR = re.compile(r'(\\\\\?\\)?[a-z]:\\windows\\', re.IGNORECASE)


# The home of the user who started us, also if that was done through pkexec or sudo
def _get_user_home():
    if os.geteuid() == 0:
        for name in ('PKEXEC_UID', 'SUDO_UID'):
            try:
                return pwd.getpwuid(int(os.environ[name])).pw_dir
            except (KeyError, ValueError):
                pass
    return GLib.get_home_dir()

# The data directories of that user and of the system, most important first.
# pkexec clears the environment, which has some of them.
def _get_data_dirs():
    user_data = os.path.join(_get_user_home(), '.local', 'share')
    dirs = [GLib.get_user_data_dir(), user_data, os.path.join(user_data, 'flatpak/exports/share')]
    dirs += GLib.get_system_data_dirs()
    dirs += ['/var/lib/flatpak/exports/share', '/var/lib/snapd/desktop']
    return list(dict.fromkeys(os.path.normpath(d) for d in dirs))

def _split_exe(path):
    return re.split(r'[/\\]', path)[-1]

# The name of the program that the command `argv` runs, None if that is not clear
def get_program_name(argv):
    argv = list(argv)
    if argv and _split_exe(argv[0]) == 'env':
        argv.pop(0)
        while argv and (argv[0].startswith('-') or '=' in argv[0]):
            argv.pop(0)
    if not argv:
        return None
    name = _split_exe(argv[0])
    if SCRIPT_RUNNERS.match(name):
        for (i, arg) in enumerate(argv[1:], 1):
            if arg == '-m':
                return argv[i + 1] if i + 1 < len(argv) else None
            if arg in ('-c', '-e', '-'):
                return None
            if arg and not arg.startswith('-'):
                return _split_exe(arg)
        return None
    if not name or WRAPPERS.match(name):
        return None
    return name


class App():
    """
    An installed application, from its desktop entry
    """
    def __init__(self, desktop_id, keyfile):
        def get(getter, key, default, *args):
            try:
                return getter('Desktop Entry', key, *args)
            except GLib.Error:
                return default
        self.id = desktop_id
        self.name = get(keyfile.get_locale_string, 'Name', '', None) or desktop_id
        self.icon = get(keyfile.get_locale_string, 'Icon', '', None)
        self.wm_class = get(keyfile.get_string, 'StartupWMClass', '')
        self.hidden = get(keyfile.get_boolean, 'NoDisplay', False)
        self.is_application = (get(keyfile.get_string, 'Type', '') == 'Application' and
                               not get(keyfile.get_boolean, 'Hidden', False))
        try:
            (_ok, self.argv) = GLib.shell_parse_argv(get(keyfile.get_string, 'Exec', ''))
        except GLib.Error:
            self.argv = []
        self.program = get_program_name(self.argv)


class AppIndex():
    """
    The installed applications, to find the one of a process
    """
    def __init__(self):
        self.by_id = {}
        self.by_program = {}
        self.by_wm_class = {}
        seen = set()
        for data_dir in _get_data_dirs():
            base = os.path.join(data_dir, 'applications')
            for (directory, _dirs, files) in os.walk(base):
                for filename in files:
                    if not filename.endswith('.desktop'):
                        continue
                    path = os.path.join(directory, filename)
                    desktop_id = os.path.relpath(path, base)[:-len('.desktop')].replace('/', '-')
                    if desktop_id in seen:
                        continue # the more important directory overrides it
                    seen.add(desktop_id)
                    self._load(desktop_id, path)

    def _load(self, desktop_id, path):
        keyfile = GLib.KeyFile()
        try:
            keyfile.load_from_file(path, GLib.KeyFileFlags.NONE)
        except GLib.Error:
            return
        app = App(desktop_id, keyfile)
        if not app.is_application or desktop_id == OWN_DESKTOP_ID:
            return
        self.by_id[desktop_id.lower()] = app
        self._add_best(self.by_wm_class, app.wm_class, app)
        self._add_best(self.by_program, app.program, app)

    # Several entries can have the same program, e.g. to open links or a game in
    # it. The main one is visible, and has its name and the fewest arguments.
    @staticmethod
    def _add_best(index, key, app):
        if not key:
            return
        key = key.lower()
        def rank(a):
            return (a.hidden, not a.id.lower().endswith(key), len(a.argv))
        if key not in index or rank(app) < rank(index[key]):
            index[key] = app

    def find_by_program(self, name):
        return self.by_program.get(name.lower()) if name else None

    # systemd units of applications are named app[-launcher]-id-pid.scope, or
    # app[-launcher]-id[@random].service. Dashes inside of the id are escaped.
    def find_by_cgroup(self, cgroup):
        for unit in reversed(cgroup.split('/')):
            match = re.match(r'app-(.+?)(-\d+\.scope|(@[^@]*)?\.service|\.slice)$', unit)
            if not match:
                continue
            parts = match.group(1).split('-')
            for i in range(len(parts)):
                name = '-'.join(parts[i:])
                name = re.sub(r'\\x([0-9a-f]{2})', lambda m: chr(int(m.group(1), 16)), name).lower()
                for index in (self.by_id, self.by_wm_class, self.by_program):
                    if name in index:
                        return index[name]
        return None


def _read_file(pid, name, limit=-1):
    try:
        with open('/proc/%d/%s' % (pid, name), 'rb') as fh:
            return fh.read(limit).decode('utf-8', 'replace')
    except OSError:
        return ''

# Return the raw command line and the path of the program
def _read_command(pid):
    try:
        exe = re.sub(r' \(deleted\)$', '', os.readlink('/proc/%d/exe' % (pid,)))
    except OSError:
        exe = '' # a kernel thread, or no permission
    return (_read_file(pid, 'cmdline', 4096), exe)

# The command line of a process as text, empty if it has exited
def read_cmdline(pid):
    try:
        return Process(pid).cmdline
    except ProcessLookupError:
        return ''

class Process():
    """
    A running process

    `app` is the installed application it belongs to, if any. `is_app` is set if
    it is the main process of an application or game.
    """
    def __init__(self, pid):
        self.pid = pid
        status = dict(line.split(':\t', 1) for line in _read_file(pid, 'status').splitlines() if ':\t' in line)
        if not status:
            raise ProcessLookupError(pid) # it has exited
        self.comm = status.get('Name', '')
        self.parent_pid = int(status.get('PPid', 0))
        uid = status.get('Uid', '').split('\t')[0]
        try:
            self.user = pwd.getpwuid(int(uid)).pw_name
        except (KeyError, ValueError):
            self.user = uid

        self.command = _read_command(pid)
        (raw, self.exe) = self.command
        self.argv = raw.rstrip('\0').split('\0') if raw.strip('\0') else []
        self.cmdline = raw.replace('\0', ' ').strip()
        self.cmdline = self.cmdline or self.exe

        self.windows_exe = None # path of the .exe, in the filesystem of the process
        self.windows_name = None
        self.is_windows_system = False
        self.app = None
        self.is_app = False
        self._find_windows_exe()

        argv0 = self.argv[0] if self.argv else ''
        # some programs overwrite their arguments with a single string
        self.argv0_name = _split_exe(re.split(r' -|: ', argv0)[0])
        self.exe_name = _split_exe(self.exe) or self.argv0_name
        if SCRIPT_RUNNERS.match(self.exe_name):
            self.program = get_program_name([self.exe_name] + self.argv[1:])
        else:
            self.program = get_program_name([self.exe_name])

    # check if it runs another program now, kernel threads never do
    def has_changed(self):
        return bool(self.cmdline) and _read_command(self.pid) != self.command

    # find which .exe is run by Wine or Proton
    def _find_windows_exe(self):
        argv0 = self.argv[0] if self.argv else ''
        is_wine = _split_exe(self.exe).startswith('wine') or (not self.exe and '\\' in argv0)
        if not is_wine:
            return
        name = _split_exe(argv0)
        paths = []
        for line in _read_file(self.pid, 'maps').splitlines():
            fields = line.split(None, 5)
            if len(fields) == 6 and WINDOWS_EXE.search(fields[5]) and fields[5] not in paths:
                paths.append(fields[5])
        same_name = [p for p in paths if _split_exe(p).lower() == name.lower()]
        if same_name or paths:
            self.windows_exe = (same_name or paths)[0]
        if self.windows_exe and not WINDOWS_EXE.search(name):
            name = _split_exe(self.windows_exe)
        if not WINDOWS_EXE.search(name):
            return # e.g. wineserver
        self.windows_name = WINDOWS_EXE.sub('', name)

        # the programs that Wine itself comes with
        install = re.match(r'(.+?)/(lib\w*/(.*/)?wine|bin)/', self.exe)
        prefix = install.group(1) if install else None
        if prefix in ('/usr', '/usr/local'):
            prefix += '/lib' # other programs are in there too
        self.is_windows_system = bool(WINDOWS_SYSTEM_DIR.match(argv0) or
                                      (prefix and (self.windows_exe or '').startswith(prefix)))

    # what makes two processes a part of the same program
    def get_identity(self):
        if self.windows_name:
            return ('windows', (self.windows_exe or self.windows_name).lower())
        if self.app:
            return ('app', self.app.id)
        return ('exe', self.exe)

    # a game or other program that was not installed by the distribution
    def is_user_program(self):
        if not self.exe or not self.program or SCRIPT_RUNNERS.match(self.exe_name):
            return False
        if '/steamapps/common/' in self.exe:
            # also has the tools that run the games
            return not re.search(r'/steamapps/common/(Proton|SteamLinuxRuntime)', self.exe)
        if SYSTEM_DIRS.match(self.exe) or self.exe.startswith('/memfd:') or '/.' in self.exe:
            return False
        # services in containers can have any path
        return not re.search(r'docker|libpod|containerd|kubepods|lxc', _read_file(self.pid, 'cgroup'))

    # a process that is certainly not the interesting one of its application
    def is_helper(self):
        return bool(re.search(r'crash', self.windows_name or self.exe_name, re.IGNORECASE) or
                    re.search(r'(^|\s)--?(type=|contentproc\b)', self.cmdline))

    def get_name(self):
        if self.windows_name:
            return self.windows_name
        if self.app:
            if self.is_app:
                return self.app.name
            # tell its processes apart
            kind = re.search(r'\s--type=([\w-]+)', self.cmdline)
            detail = kind.group(1) if kind else self.comm
            if detail and detail.lower() not in (self.app.name.lower(), self.exe_name[:15].lower()):
                return '%s (%s)' % (self.app.name, detail)
            return self.app.name
        return self.program or self.exe_name or self.argv0_name or self.comm


class ProcessList():
    """
    The running processes. Only what has changed is read again by an update, so
    it is much faster than the first one.
    """
    def __init__(self):
        self.apps = AppIndex()
        self.processes = {}
        self.new_until = {} # when to stop reading a recently started process again

    # Return all processes, the most recent first
    def update(self):
        now = time.monotonic()
        pids = {int(entry) for entry in os.listdir('/proc') if entry.isdigit()}
        is_first = not self.processes
        for pid in self.processes.keys() - pids:
            del self.processes[pid]
            self.new_until.pop(pid, None)

        for pid in pids:
            old = self.processes.get(pid)
            is_changed = old is None or old.has_changed()
            if is_changed and not is_first:
                self.new_until[pid] = now + NEW_PROCESS_SECONDS
            elif self.new_until.get(pid, now) < now:
                del self.new_until[pid]
            # a process gets another parent when its own one exits
            if (is_changed or pid in self.new_until or
                (old.parent_pid and old.parent_pid not in pids)):
                try:
                    self.processes[pid] = Process(pid)
                except ProcessLookupError:
                    self.processes.pop(pid, None)
                    self.new_until.pop(pid, None)

        _find_apps(self.processes, self.apps)
        _find_main_processes(self.processes)
        return sorted(self.processes.values(), key=lambda p: p.pid, reverse=True)

def _find_apps(processes, apps):
    by_cgroup = {}
    for process in processes.values():
        if process.windows_name:
            continue
        process.app = apps.find_by_program(process.program)
        if not process.app and process.exe:
            app = apps.find_by_cgroup(_read_file(process.pid, 'cgroup').strip())
            if app:
                by_cgroup.setdefault(app.id, (app, []))[1].append(process)

    # The cgroup has everything that an application has started. If no program
    # has its name, then the first one is the application, e.g. its electron.
    found = {p.app.id for p in processes.values() if p.app}
    for (app, members) in by_cgroup.values():
        if app.id in found:
            continue
        members = [p for p in members if p.exe_name and not p.is_user_program() and
                   (not WRAPPERS.match(p.exe_name) or re.match('java|electron', p.exe_name))]
        if members:
            main = min(members, key=lambda p: p.pid)
            for process in members:
                if process.exe == main.exe and process.program == main.program:
                    process.app = app

def _find_main_processes(processes):
    def has_same_ancestor(process):
        seen = set() # the list is not a snapshot, so do not rely on it being a tree
        parent = processes.get(process.parent_pid)
        while parent and parent.pid not in seen:
            if parent.get_identity() == process.get_identity():
                return True
            seen.add(parent.pid)
            parent = processes.get(parent.parent_pid)
        return False

    for process in processes.values():
        if process.windows_name:
            candidate = not process.is_windows_system
        elif process.app:
            candidate = not process.app.hidden
        else:
            candidate = process.is_user_program()
        process.is_app = (candidate and process.pid != os.getpid() and
                          not process.is_helper() and not has_same_ancestor(process))


class IconLoader():
    """
    Loads the icons of processes, and keeps them for the next time
    """
    def __init__(self, size):
        self.size = size
        self.cache = {}
        self.theme = Gtk.IconTheme.get_default()
        known = self.theme.get_search_path()
        paths = [os.path.join(_get_user_home(), '.icons')]
        paths += [os.path.join(d, 'icons') for d in _get_data_dirs()]
        for path in paths:
            if path not in known:
                self.theme.append_search_path(path)
        # the settings can change the theme, and new applications can be installed
        self.theme.connect('changed', lambda theme: self.cache.clear())

    def get_icon(self, process):
        icon = None
        if process.windows_exe and not process.is_windows_system:
            icon = self._get_cached(('windows', process.windows_exe), self._load_windows_icon, process)
        elif process.app and process.app.icon:
            icon = self._get_cached(('name', process.app.icon), self._load_icon, process.app.icon)
        return icon or self._get_cached(('name', FALLBACK_ICON), self._load_icon, FALLBACK_ICON)

    def _get_cached(self, key, load, arg):
        if key not in self.cache:
            try:
                self.cache[key] = load(arg)
            except OSError:
                return None # the process may have exited, so try again for the next one
            except GLib.Error:
                self.cache[key] = None
        return self.cache[key]

    def _load_icon(self, name):
        if os.path.isabs(name):
            return GdkPixbuf.Pixbuf.new_from_file_at_size(name, self.size, self.size)
        # some entries have the name of a file, which is not allowed
        name = re.sub(r'\.(png|svg|xpm)$', '', name)
        return self.theme.load_icon(name, self.size, Gtk.IconLookupFlags.FORCE_SIZE)

    def _load_windows_icon(self, process):
        # Proton runs games in a container, where paths can be different
        path = '/proc/%d/root%s' % (process.pid, process.windows_exe)
        # do not wait if it was replaced by a pipe
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        with open(fd, 'rb') as fh:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            data = peicon.read_icon(fh, self.size)
        if data is None:
            return None
        loader = GdkPixbuf.PixbufLoader()
        try:
            loader.write(data)
        finally:
            loader.close()
        pixbuf = loader.get_pixbuf()
        if pixbuf is None:
            return None
        return pixbuf.scale_simple(self.size, self.size, GdkPixbuf.InterpType.BILINEAR)
