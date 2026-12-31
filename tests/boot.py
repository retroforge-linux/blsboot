#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Boots the loader in QEMU, on U-Boot, edk2 and OpenABL, and checks what it starts. Run it with tests/run.sh.

    boot.py <blsbootaa64.efi> [word...]     every case, or those with one of the words in their name

Each case makes a disk like an A/B system's: an ESP with the loader, and a partition for each of the slots a and
b, with an entry, a kernel, an initramfs and devicetrees. The initramfs prints the kernel's command line, which
names the slot, and a property of the devicetree, which names the slot it is from and its model.
"""
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

FILES = Path('/test')  # tests/Dockerfile
WORK = Path(tempfile.mkdtemp(prefix='blsboot-'))
EDK2 = '/usr/share/qemu-efi-aarch64/QEMU_EFI.fd'
UBOOT = '/usr/lib/u-boot/qemu_arm64/u-boot.bin'

# QEMU's options for each firmware, and what it prints when it is about to start the loader.
FIRMWARE = {
    'uboot': (['-bios', UBOOT], b'Booting: virtio'),
    'edk2': (['-bios', EDK2], b'BdsDxe: starting'),
    'openabl': (['-bios', EDK2, '-kernel', FILES / 'openabl.efi'], b'TEST OpenABL'),
}
# What the firmware calls QEMU's machine, and models it knows nothing of.
BOARD = 'linux,dummy-virt'
MODELS = [f'Handheld {n:02}' for n in range(42)]
LONG = 'handheld 42 with a name much longer than any console is wide, which has to be cut off at the last column'

UP, DOWN, ENTER = b'\x1b[A', b'\x1b[B', b'\r'
PICKER = b'Which device is this?'
PARTITION = {'esp': 1, 'a': 2, 'b': 3}
MIB = 1 << 20


def run(*args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, capture_output=True, text=True, **kwargs).stdout


def qemu(machine, *args):
    return [str(a) for a in ('qemu-system-aarch64', '-M', machine, '-cpu', 'cortex-a57', '-m', 1024,
                             '-nic', 'none', '-nographic', '-no-reboot', *args)]


# --- what goes on the disks ---------------------------------------------------------------------

def make_files():
    """The kernel, its initramfs, and the devicetrees each slot can have, in WORK."""
    root = WORK / 'root'
    for directory in ('bin', 'proc', 'sys'):
        (root / directory).mkdir(parents=True)
    shutil.copy(FILES / 'busybox', root / 'bin')
    init = root / 'init'
    init.write_text('''#!/bin/busybox sh
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t sysfs sysfs /sys
echo "TEST cmdline: $(/bin/busybox cat /proc/cmdline)"
echo "TEST tree: $(/bin/busybox cat /proc/device-tree/test-tree 2>/dev/null)"
/bin/busybox poweroff -f
''')
    init.chmod(0o755)
    run('sh', '-c', f'cd {root} && find . | cpio -o -H newc | gzip >{WORK}/initramfs.img')
    run('sh', '-c', f'gzip -n -c {FILES}/Image >{WORK}/Image.gz')

    # QEMU's own devicetree, for the machine without ACPI tables and the one with them.
    run(*qemu(f'virt,acpi=off,dumpdtb={WORK}/dt.big'))
    run(*qemu(f'virt,dumpdtb={WORK}/acpi.big', '-bios', EDK2))
    with ThreadPoolExecutor() as pool:
        list(pool.map(lambda args: make_dtbs(*args), [(kind, slot) for kind in ('dt', 'acpi') for slot in 'ab']))


def make_dtbs(kind, slot):
    def dtb(source, path, model, *puts):
        shutil.copy(source, path)
        for put in (('-t', 's', path, '/', 'test-tree', f'{slot}:{model}'), *puts):
            run('fdtput', *put)

    base = WORK / f'{kind}-{slot}.dtb'
    run('dtc', '-q', '-I', 'dtb', '-O', 'dtb', '-o', base, WORK / f'{kind}.big')
    # The board the firmware names.
    (WORK / f'board-{kind}-{slot}').mkdir()
    dtb(base, WORK / f'board-{kind}-{slot}' / 'board.dtb', BOARD)
    # Others, told apart by nothing but their model. The reserved memory is where OpenABL notes the boot picture.
    # The file names are not in the order of the models.
    splash = '/reserved-memory/splash_region@e1000000'
    for put in (('-t', 's', base, '/', 'compatible', 'test,none'), ('-c', base, '/reserved-memory'),
                ('-t', 'i', base, '/reserved-memory', '#address-cells', 2),
                ('-t', 'i', base, '/reserved-memory', '#size-cells', 2), (base, '/reserved-memory', 'ranges'),
                ('-c', base, splash), ('-t', 'x', base, splash, 'reg', 0, 'e1000000', 0, 1000), (base, splash, 'no-map')):
        run('fdtput', *put)
    others = WORK / f'others-{kind}-{slot}'
    others.mkdir()
    for number, model in enumerate(MODELS + [LONG]):
        path = others / f'{90 - number}.dtb'
        dtb(base, path, model, ('-t', 's', path, '/', 'model', model))


class Disk:
    """A disk with the loader on its ESP and a slot on each of two partitions, and the machine it is in."""

    def __init__(self, case, firmware, tries_a='+3', acpi=False, dtbs='others', slot_dtbs=True, esp_dtbs=None,
                 loader=True, device=None, kernel_a=True, compress=True, interrupted=False):
        self.firmware, self.machine = firmware, 'virt' if acpi else 'virt,acpi=off'
        self.image = WORK / f'{case.name}-{len(case.disks)}.img'
        case.disks.append(self)
        kind = 'acpi' if acpi else 'dt'
        # OpenABL takes its Device model's tree from the partition the loader is on.
        esp_dtbs = firmware == 'openabl' if esp_dtbs is None else esp_dtbs

        with open(self.image, 'wb') as image:
            image.truncate(400 * MIB)
        run('sgdisk', '-o', '-n', '1:2048:+128M', '-t', '1:EF00', '-n', '2:0:+128M', '-n', '3:0:+128M', self.image)
        self.start = {name: int(re.search(r'First sector: (\d+)', run('sgdisk', '-i', number, self.image)).group(1))
                      for name, number in PARTITION.items()}
        for name, start in self.start.items():
            run('mkfs.vfat', '-F', 32, '-s', 1, '--offset', start, self.image, 128 * 1024)
            self.mkdir(name, 'loader')

        self.write('esp', 'loader/loader.conf', 'default os-a.conf\n')
        self.write('esp', 'loader/blsboot-verbose', '')
        if loader:
            self.mkdir('esp', 'EFI', 'EFI/BOOT')
            self.copy('esp', LOADER, 'EFI/BOOT/BOOTAA64.EFI')
        if esp_dtbs:
            self.copy('esp', WORK / f'{dtbs}-{kind}-a', 'dtbs')
        if device:
            self.write('esp', 'loader/blsboot-device', device)
        for slot in 'ab':
            self.mkdir(slot, 'loader/entries')
            if slot == 'b' or kernel_a:
                self.copy(slot, WORK / 'Image.gz' if compress else FILES / 'Image', 'vmlinuz')
            self.copy(slot, WORK / 'initramfs.img', 'initramfs.img')
            if slot_dtbs:
                self.copy(slot, WORK / f'{dtbs}-{kind}-{slot}', 'dtbs')
            self.write(slot, f'loader/entries/os-{slot}{tries_a if slot == "a" else "+3"}.conf',
                       f'title OS ({slot})\nversion 1\nsort-key os\nlinux /vmlinuz\ninitrd /initramfs.img\n'
                       f'options console=ttyAMA0 slot={slot} quiet\n')
        if interrupted:
            self.write('a', 'loader/entries/os-a+2-1.conf', 'title OS (a)\nversion 1')

    def at(self, partition):
        return f'{self.image}@@{self.start[partition] * 512}'

    def mkdir(self, partition, *paths):
        run('mmd', '-i', self.at(partition), *(f'::/{path}' for path in paths))

    def copy(self, partition, source, path):
        run('mcopy', '-s', '-i', self.at(partition), source, f'::/{path}')

    def write(self, partition, path, text):
        run('mcopy', '-i', self.at(partition), '-', f'::/{path}', input=text)

    def remove(self, partition, path):
        run('mdeltree', '-i', self.at(partition), f'::/{path}')

    def entries(self):
        """The names of the slots' entries, which carry the tries."""
        return [Path(line).stem for slot in 'ab'
                for line in run('mdir', '-b', '-i', self.at(slot), '::/loader/entries').split()]

    def confirm(self):
        """What a system does once it is up: its entry gets all its tries back."""
        for slot in 'ab':
            for name in self.entries():
                if name.startswith(f'os-{slot}') and name != f'os-{slot}+3':
                    run('mren', '-i', self.at(slot), f'::/loader/entries/{name}.conf', f'os-{slot}+3.conf')

    def picked(self):
        """What the picker saved: the firmware's name for the board, and the model. None if it saved nothing."""
        try:
            text = run('mtype', '-i', self.at('esp'), '::/loader/blsboot-device')
        except subprocess.CalledProcessError:
            return None
        lines = dict(line.split(' ', 1) for line in text.splitlines() if line and line[0] != '#')
        return lines['firmware'], lines['model']

    def boot(self, keys=(), early=None, at=None, hold=False, model='', switch_off=False, limit=170):
        """Runs the machine until it powers off, or the loader gives up.

        keys        pressed one after another once the picker shows
        early       a key pressed before that: when the firmware is about to start the loader, or when `at` shows
        hold        early is held down until the picker shows, or the kernel starts
        model       OpenABL's Device model
        switch_off  switch the machine off when the picker shows
        """
        options, starting = FIRMWARE[self.firmware]
        options = [*options, '-append', model] if self.firmware == 'openabl' else options
        machine = subprocess.Popen(
            qemu(self.machine, *options, '-drive', f'if=none,file={self.image},format=raw,id=disk',
                 '-device', 'virtio-blk-device,drive=disk'),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        console, asked, gave_up, pressed, lit = b'', None, None, 0, None
        end = time.time() + limit

        def read(seconds):
            nonlocal console
            if not select.select([machine.stdout], [], [], seconds)[0]:
                return True
            data = os.read(machine.stdout.fileno(), 65536)
            console += data
            return bool(data)

        def press(key):
            try:
                machine.stdin.write(key)
                machine.stdin.flush()
            except BrokenPipeError:
                pass

        while time.time() < end and read(0.05 if hold and not asked else 0.5):
            if early and not asked and (at or starting) in console and b'EFI stub' not in console:
                if not pressed or hold and time.time() - pressed > 0.05:
                    press(early)
                    pressed = time.time()
            if not asked and PICKER in console:
                asked = time.time()
                if switch_off:
                    time.sleep(1)
                    break
                if hold:  # what is left of the held key still moves the highlight
                    while time.time() < asked + 1.5:
                        read(0.1)
                    lit = re.findall(rb'> (Handheld \d\d)', console)
                for key in keys:
                    time.sleep(0.15)
                    press(key)
            if asked and not gave_up and b'not starting it' in console:
                gave_up = time.time()
            # The firmware's own prompt is next. OpenABL's code powers off instead.
            if b'no entry could be started' in console and self.firmware != 'openabl':
                break
        machine.kill()
        machine.wait()

        console = console.replace(b'\r', b'').decode(errors='replace')
        cmdline = re.search(r'TEST cmdline: (.*)', console)
        tree = re.search(r'TEST tree: (.*)', console)
        slot = cmdline and re.search(r'slot=(.)', cmdline.group(1))
        splash = re.findall(r'splash: .*the display (.*)', console)
        self.console = console
        return SimpleNamespace(
            console=console, asked=bool(asked), slot=slot and slot.group(1), tree=tree and tree.group(1),
            cmdline=cmdline and cmdline.group(1), loader='blsboot: ' in console, splash=splash and splash[-1],
            waited=round(gave_up - asked) if gave_up else None, lit=lit and lit[-1].decode())


# --- the cases ----------------------------------------------------------------------------------

CASES = []


class Case:
    def __init__(self, function, firmware):
        self.name = f'{firmware}-{function.__name__.removeprefix("openabl_").replace("_", "-")}'
        self.about, self.function, self.firmware = function.__doc__, function, firmware
        self.disks, self.failed = [], []

    def disk(self, **what):
        return Disk(self, self.firmware, **what)

    def check(self, what, got, want):
        if got != want:
            self.failed.append(f'{what}\n      got  {got!r}\n      want {want!r}')

    def run(self):
        started = time.time()
        try:
            self.function(self)
        except Exception as error:  # pylint: disable=broad-except
            detail = getattr(error, 'stderr', None) or traceback.format_exc()
            self.failed.append(f'the test itself failed: {error}\n{detail}')
        text = f'{"FAIL" if self.failed else "ok  "} {self.name}: {self.about} ({time.time() - started:.0f} s)'
        for failure in self.failed:
            text += f'\n    {failure}'
        if self.failed and self.disks:
            tail = getattr(self.disks[-1], 'console', '').splitlines()[-25:]
            text += '\n    the end of the console:\n' + '\n'.join(f'    | {line}' for line in tail)
        for disk in self.disks:
            disk.image.unlink(missing_ok=True)
        print(text, flush=True)
        return not self.failed


def case(*firmwares):
    def add(function):
        CASES.extend(Case(function, firmware) for firmware in firmwares)
        return function
    return add


@case('uboot', 'edk2')
def tries(t):
    """a board the firmware names is never asked for, and each start is counted"""
    disk = t.disk(dtbs='board')
    for left in ('os-a+2-1', 'os-a+1-2'):
        r = disk.boot()
        t.check('boots slot a, asks nothing', (r.asked, r.slot, r.tree), (False, 'a', f'a:{BOARD}'))
        t.check('one try counted', disk.entries(), [left, 'os-b+3'])
    t.check('nothing saved', disk.picked(), None)


@case('uboot', 'edk2')
def out_of_tries(t):
    """a slot out of tries is left for the other"""
    disk = t.disk(dtbs='board', tries_a='+0-3')
    r = disk.boot()
    t.check('boots slot b with its own tree', (r.slot, r.tree), ('b', f'b:{BOARD}'))
    t.check('tries', disk.entries(), ['os-a+0-3', 'os-b+2-1'])


@case('uboot', 'edk2')
def no_kernel(t):
    """a slot that can't start falls through to the other, and the device is asked for once"""
    disk = t.disk(kernel_a=False)
    r = disk.boot(keys=[DOWN, ENTER])
    t.check('boots slot b', (r.slot, r.tree), ('b', 'b:Handheld 01'))
    t.check('asked once', r.console.count('devicetree for "Handheld 01"'), 2)
    t.check('tries', disk.entries(), ['os-a+2-1', 'os-b+2-1'])


@case('uboot')
def interrupted(t):
    """a count cut short by a power loss, which leaves two files, does no harm"""
    disk = t.disk(dtbs='board', interrupted=True)
    r = disk.boot()
    t.check('boots slot a', (r.slot, r.tree), ('a', f'a:{BOARD}'))
    t.check('one entry left, with one try counted', disk.entries(), ['os-a+2-1', 'os-b+3'])


@case('uboot', 'edk2')
def no_dtbs(t):
    """with no devicetrees at all it starts nothing"""
    disk = t.disk(slot_dtbs=False)
    r = disk.boot()
    t.check('asks nothing, starts nothing', (r.asked, r.slot), (False, None))
    t.check('no try spent', disk.entries(), ['os-a+3', 'os-b+3'])


@case('uboot', 'edk2')
def pick(t):
    """a board the firmware can't name: asks once, and a held key changes the pick"""
    disk = t.disk()
    number = 30 if t.firmware == 'edk2' else 3  # past the first screen on one of them
    r = disk.boot(keys=[DOWN] * number + [ENTER])
    t.check('asks, and boots the pick', (r.asked, r.slot, r.tree), (True, 'a', f'a:{MODELS[number]}'))
    t.check('the highlight was on it', f'> {MODELS[number]}' in r.console, True)
    t.check('the pick is saved', disk.picked(), (BOARD, MODELS[number]))
    t.check('one try counted', disk.entries(), ['os-a+2-1', 'os-b+3'])
    r = disk.boot()
    t.check('not asked again', (r.asked, r.tree), (False, f'a:{MODELS[number]}'))
    disk.confirm()
    r = disk.boot(early=DOWN, hold=True, keys=[UP, ENTER])
    first = re.search(r'> (Handheld \d\d)', r.console)
    t.check('asks, starting on the pick', (r.asked, first and first.group(1)), (True, MODELS[number]))
    new = MODELS[MODELS.index(r.lit) - 1] if r.lit else None
    t.check('boots and saves the new pick', (r.tree, disk.picked()), (f'a:{new}', (BOARD, new)))


@case('uboot', 'edk2')
def wrap(t):
    """up from the top of the list goes to its end, and a long name is saved whole"""
    disk = t.disk()
    r = disk.boot(keys=[UP, ENTER])
    t.check('boots the last', (r.tree, disk.picked()), (f'a:{LONG}', (BOARD, LONG)))
    r = disk.boot()
    t.check('not asked again', (r.asked, r.tree), (False, f'a:{LONG}'))


@case('uboot', 'edk2')
def held_key(t):
    """a key held down asks on a board the firmware names too"""
    disk = t.disk(dtbs='board')
    r = disk.boot(early=DOWN, hold=True, keys=[ENTER])
    t.check('asks, boots the pick, saves it', (r.asked, r.tree, disk.picked()), (True, f'a:{BOARD}', (BOARD, BOARD)))


@case('uboot', 'edk2')
def key_before(t):
    """one press before the loader starts is enough"""
    r = t.disk(dtbs='board').boot(early=DOWN, keys=[ENTER])
    t.check('asks', (r.asked, r.tree), (True, f'a:{BOARD}'))


@case('uboot', 'edk2')
def key_during(t):
    """one press while the loader reads the kernel is enough"""
    r = t.disk(dtbs='board').boot(early=DOWN, at=b'blsboot: entry', keys=[ENTER])
    t.check('asks', (r.asked, r.tree), (True, f'a:{BOARD}'))


def no_key(t, model=''):
    disk = t.disk()
    r = disk.boot(model=model)
    t.check('asks, says it does not start, starts nothing', (r.asked, 'it does not start.' in r.console, r.slot),
            (True, True, None))
    t.check(f'after 30 seconds ({r.waited})', 28 <= (r.waited or 0) <= 36, True)
    t.check('no try spent, nothing saved', (disk.entries(), disk.picked()), (['os-a+3', 'os-b+3'], None))
    return r


@case('uboot', 'edk2')
def timeout(t):
    """with no match and no key it starts nothing"""
    no_key(t)


@case('edk2')
def switched_off(t):
    """switching off at the picker spends no try"""
    disk = t.disk()
    disk.boot(switch_off=True)
    t.check('no try spent, nothing saved', (disk.entries(), disk.picked()), (['os-a+3', 'os-b+3'], None))


@case('edk2')
def acpi(t):
    """firmware with ACPI tables and no devicetree: asks, and boots the pick"""
    disk = t.disk(acpi=True)
    r = disk.boot(keys=[DOWN, DOWN, ENTER])
    t.check('asks, boots the pick', (r.asked, r.tree), (True, f'a:{MODELS[2]}'))
    t.check('it says why', 'Its firmware does not say.' in r.console, True)
    r = disk.boot()
    t.check('not asked again', (r.asked, r.tree), (False, f'a:{MODELS[2]}'))


@case('uboot')
def moved(t):
    """a pick made on another board is not used"""
    disk = t.disk(device=f'firmware Another Board\nmodel {MODELS[7]}\n')
    r = disk.boot(keys=[ENTER])
    t.check('asks, and replaces it', (r.asked, r.tree, disk.picked()), (True, f'a:{MODELS[0]}', (BOARD, MODELS[0])))


@case('uboot')
def by_hand(t):
    """a file written by hand, with Windows line ends and no firmware line, is used"""
    r = t.disk(device=f'model {MODELS[7]}\r\n').boot()
    t.check('asks nothing', (r.asked, r.tree), (False, f'a:{MODELS[7]}'))


@case('edk2')
def pick_is_gone(t):
    """a pick there is no devicetree for: asks"""
    r = t.disk(device=f'firmware {BOARD}\nmodel Withdrawn\n').boot(keys=[ENTER])
    t.check('asks', (r.asked, r.tree), (True, f'a:{MODELS[0]}'))


@case('openabl')
def like_openabl(t):
    """starts what OpenABL starts by itself, by its Device model, and asks nothing"""
    alone, disk = t.disk(loader=False, esp_dtbs=False, compress=False), t.disk()
    want = alone.boot(model=MODELS[7])
    t.check('OpenABL by itself', (want.loader, want.slot, want.tree), (False, 'a', f'a:{MODELS[7]}'))
    r = disk.boot(model=MODELS[7])
    t.check('the loader ran and asked nothing', (r.loader, r.asked), (True, False))
    t.check('same slot, tree and command line', (r.slot, r.tree, r.cmdline), (want.slot, want.tree, want.cmdline))
    t.check('same tries', disk.entries(), alone.entries())
    t.check('the boot picture is handed over alike', (bool(r.splash), r.splash), (True, want.splash))
    r = disk.boot(model=MODELS[21])
    t.check('follows a change of the Device model', (r.asked, r.tree), (False, f'a:{MODELS[21]}'))


@case('openabl')
def openabl_held_key(t):
    """a held volume key, which opens OpenABL's menu, does not ask"""
    r = t.disk().boot(model=MODELS[7], early=DOWN, hold=True)
    t.check('asks nothing', (r.loader, r.asked, r.tree), (True, False, f'a:{MODELS[7]}'))


@case('openabl')
def openabl_other_slot(t):
    """a slot out of tries, or without a kernel, is left for the other"""
    for what in ({'tries_a': '+0-3'}, {'kernel_a': False}):
        r = t.disk(**what).boot(model=MODELS[7])
        t.check(f'{what}: boots slot b', (r.asked, r.slot, r.tree), (False, 'b', f'b:{MODELS[7]}'))


@case('openabl')
def openabl_tree_only_on_esp(t):
    """a slot without the Device model's tree boots with the one OpenABL installed, and asks nothing"""
    disk = t.disk()
    for slot in 'ab':
        disk.remove(slot, f'dtbs/{90 - 7}.dtb')
    r = disk.boot(model=MODELS[7])
    t.check('asks nothing', (r.loader, r.asked, r.slot, r.tree), (True, False, 'a', f'a:{MODELS[7]}'))


@case('openabl')
def openabl_no_model(t):
    """no Device model set: asks, and boots the pick"""
    r = t.disk().boot(model='unset', keys=[DOWN, ENTER])
    t.check('asks', (r.asked, r.tree), (True, f'a:{MODELS[1]}'))


@case('openabl')
def openabl_no_model_no_key(t):
    """no Device model set and no key: starts nothing and goes back to OpenABL"""
    t.check('back in OpenABL', 'TEST back in OpenABL' in no_key(t, model='unset').console, True)


@case('openabl')
def openabl_unknown_model(t):
    """a Device model there is no devicetree for, and no key: the same"""
    t.check('back in OpenABL', 'TEST back in OpenABL' in no_key(t, model='Another Board').console, True)


def main():
    words = sys.argv[2:]
    cases = [c for c in CASES if not words or any(word in c.name for word in words)]
    if not cases:
        sys.exit(f'no case has {" or ".join(words)} in its name; they are:\n  ' + '\n  '.join(c.name for c in CASES))
    make_files()
    # Half of the processors: QEMU emulates, and a case that runs too slowly reaches its time limit. The longest
    # cases first.
    cases.sort(key=lambda c: not re.search('pick$|no-key|unknown|timeout|like', c.name))
    with ThreadPoolExecutor(max(1, min(12, (os.cpu_count() or 2) // 2))) as pool:
        passed = sum(pool.map(Case.run, cases))
    print(f'{passed} of {len(cases)} passed')
    sys.exit(passed != len(cases))


if __name__ == '__main__':
    LOADER = Path(sys.argv[1])
    try:
        main()
    finally:
        shutil.rmtree(WORK)
