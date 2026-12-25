#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Собирает дефайны из цепочки
    trunk/.config + trunk/linux-4.4.x/.config -> user-обвязка (cflags.mk) -> CFLAGS
и ВЖИВЛЯЕТ их в существующий c_cpp_properties.json (корень проекта).

Файл правится как ТЕКСТ: заменяется (или вставляется) только массив
"defines", всё остальное — комментарии, includePath, compilerPath и пр. —
сохраняется как есть. JSON-парсер не используется, JSONC безопасен.
Если файла нет — записывается полный шаблон (см. make_default_config).

Версия под сорцы GH-X padavan-4.4 (niwifi3):
  - toolchain uclibc (toolchain-mipsel/toolchain-4.4.x/bin/mipsel-linux-uclibc-gcc),
    путь к компилятору ищется динамически по дереву, а не вшит;
  - cflags.mk может лежать и в user/, и в user/shared/ — путь ищется;
  - board-обвязка: user/boards.mk, user/shared/boards.mk или user/shared/board.mk
    (именно из неё -DBOARD_HAS_5G_RADIO и прочие BOARD_* попадают в CFLAGS);
  - gpioutils.h тоже ищется в обоих возможных местах;
  - STORAGE_ENABLED (а с ней и -DUSE_STORAGE) вычисляется в user/Makefile,
    который проба не выполняет, — поэтому её логика повторена в пробнике:
    CONFIG_BLK_DEV_SD из ядерного .config -> STORAGE_ENABLED=y;
  - макросы из генерённого user/shared/include/ralink_board.h добавляются
    отдельно: через -D они не приходят.

Запуск: python3 defines_gen.py   (из корня репо или из trunk)
"""
import glob, os, re, subprocess, sys


DEFAULT_CONFIG_T = """{
    "configurations": [
        {
            "name": "Padavan 4.4.x",
            // "compileCommands": [
            //     "${workspaceFolder}/compile_commands.json"
            // ],
            "includePath": [
                "${workspaceFolder}/trunk/linux-4.4.x/include/**",
                "${workspaceFolder}/trunk/linux-4.4.x/arch/mips/include/**",
                "${workspaceFolder}/trunk/user/shared/**",
                "${workspaceFolder}/trunk/linux-4.4.x/drivers/net/ethernet/**"
            ],
            "forcedInclude": [
%(forced)s            ],
            "compilerPath": "%(compiler)s",
            "cStandard": "gnu99",
            "intelliSenseMode": "linux-gcc-x64",
            "browse": {
                "limitSymbolsToIncludedHeaders": false
            }
        }
    ],
    "version": 4
}
"""


def run_make(args, cwd=None):
    return subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True)


def _grab(tag, out):
    for line in out.splitlines():
        if line.startswith(tag + '='):
            return line[len(tag) + 1:].strip()
    return ''


def find_cflags(trunk):
    """cflags.mk: user/cflags.mk или user/shared/cflags.mk — зависит от форка."""
    for rel in ('user/cflags.mk', 'user/shared/cflags.mk'):
        p = os.path.join(trunk, rel)
        if os.path.isfile(p):
            return p
    hits = glob.glob(os.path.join(trunk, 'user', '**', 'cflags.mk'),
                     recursive=True)
    return sorted(hits)[0] if hits else None


def find_trunk():
    """trunk = каталог, где лежит cflags.mk (user/ или user/shared/)."""
    d = os.path.abspath(os.getcwd())
    while True:
        for cand in (d, os.path.join(d, 'trunk')):
            if find_cflags(cand):
                return cand
        up = os.path.dirname(d)
        if up == d:
            sys.exit('Не нашёл cflags.mk (user/ или user/shared/) ни здесь, ни выше.\n'
                     'Запускай из каталога репозитория padavan-4.4.')
        d = up


def find_root(trunk):
    if os.path.basename(trunk) == 'trunk':
        return os.path.dirname(trunk)
    return trunk


def find_kernel_config(trunk):
    """trunk/linux-4.4.x/.config."""
    hits = sorted(glob.glob(os.path.join(trunk, 'linux-4.4*', '.config')))
    return hits[0] if hits else None


def _ws_path(root, real_path):
    """Абсолютный путь -> ${workspaceFolder}/..."""
    return '${workspaceFolder}/' + os.path.relpath(real_path, root)


def detect_compiler(root):
    """Ищем кросс-компилятор; в GH-X — uclibc, в padavan-ng — musl."""
    pats = [
        os.path.join(root, 'toolchain-mipsel', 'toolchain-*', 'bin',
                     'mipsel-linux-*-gcc'),
        os.path.join(root, 'toolchain', 'mipsel-linux-*', 'bin',
                     'mipsel-linux-*-gcc'),
        os.path.join(root, 'toolchain*', 'bin', 'mipsel-linux-*-gcc'),
    ]
    hits = []
    for p in pats:
        hits += glob.glob(p)
    hits = sorted(set(hits))
    if not hits:
        return None
    for p in hits:                       # uclibc приоритетнее
        if 'uclibc' in p:
            return p
    for p in hits:
        if 'musl' in p:
            return p
    return hits[0]


def detect_gpioutils(trunk):
    for rel in ('user/shared/gpioutils.h',
                'user/shared/src/gpioutils.h',
                'user/shared/include/gpioutils.h'):
        if os.path.isfile(os.path.join(trunk, rel)):
            return rel
    return None


def _mk_probe(trunk, body):
    probe_name = '.probe_tmp.mk'
    probe_path = os.path.join(trunk, probe_name)
    with open(probe_path, 'w') as f:
        f.write(body)
    try:
        r = run_make(['make', '-f', probe_name, 'print'], cwd=trunk)
    finally:
        try:
            os.remove(probe_path)
        except OSError:
            pass
    if r.returncode != 0:
        print('  make-проба упала:\n%s' % r.stderr.strip())
        return None
    return _grab('__CF__', r.stdout)


def _config_includes(trunk, kcfg):
    """Оба конфига + повтор логики user/Makefile для STORAGE_ENABLED."""
    return ('-include %s\n-include %s\n'
            'STORAGE_ENABLED := n\n'
            'ifdef CONFIG_BLK_DEV_SD\n'
            'STORAGE_ENABLED := y\n'
            'endif\n'
            % (os.path.join(trunk, '.config'), kcfg))


def _board_include(trunk):
    """board-обвязка: user/boards.mk (падаван-ng), user/shared/boards.mk
    или user/shared/board.mk (ханьвские 4.4-сорцы). Берём то, что есть."""
    for rel in ('user/boards.mk', 'user/shared/boards.mk', 'user/shared/board.mk'):
        if os.path.isfile(os.path.join(trunk, rel)):
            return '-include %s\n' % os.path.join(trunk, rel)
    return '-include $(wildcard $(TOPDIR)/user/boards.mk)\n'


def probe_full(trunk, kcfg, cflags):
    """Полная цепочка: оба .config -> Makefile -> board -> cflags.mk."""
    return _mk_probe(trunk, (
        'TOPDIR := %s\nROOTDIR := %s\n'
        '%s'
        'include $(TOPDIR)/Makefile\n'
        '%s'
        'include %s\n'
        'print:\n'
        '\t@echo __CF__=$(CFLAGS) $(EXTRA_CFLAGS)\n')
        % (trunk, trunk, _config_includes(trunk, kcfg),
           _board_include(trunk), cflags))


def probe_board(trunk, kcfg, cflags):
    """Запас №1: оба .config + board-обвязка + cflags.mk."""
    return _mk_probe(trunk, (
        'TOPDIR := %s\nROOTDIR := %s\n'
        '%s'
        '%s'
        'include %s\n'
        'print:\n'
        '\t@echo __CF__=$(CFLAGS)\n')
        % (trunk, trunk, _config_includes(trunk, kcfg),
           _board_include(trunk), cflags))


def probe_minimal(trunk, kcfg, cflags):
    """Запас №2: оба .config + cflags.mk."""
    return _mk_probe(trunk, (
        'TOPDIR := %s\nROOTDIR := %s\n'
        'BOARD_NUM_USB_PORTS ?= 0\n'
        '%s'
        'include %s\n'
        'print:\n'
        '\t@echo __CF__=$(CFLAGS)\n')
        % (trunk, trunk, _config_includes(trunk, kcfg), cflags))


def _esc(d):
    """Кавычки и бэкслеши -> вид для json-строки."""
    return d.replace('\\', '\\\\').replace('"', '\\"')


def _defines_block(defines, pad):
    """Массив defines с отступом pad (до ключа 'defines')."""
    items = (',\n').join('%s    "%s"' % (pad, _esc(d)) for d in defines)
    return '"defines": [\n%s\n%s]' % (items, pad)


def write_defines(out_path, defines):
    """Хирургия текстом: трогаем ТОЛЬКО массив defines."""
    if not os.path.isfile(out_path):
        # нет файла — пишем полный шаблон, в него вставляем defines
        text = DEFAULT_CONFIG
        mb = re.search(r'([ \t]*)"(browse)"', text)
        pad = mb.group(1)
        text = (text[:mb.start()] + pad + _defines_block(defines, pad) +
                ',\n' + text[mb.start():])
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write(text)
        return 'файла не было — записан полный шаблон с defines'

    with open(out_path, encoding='utf-8') as f:
        text = f.read()

    # 1) массив defines уже есть — заменяем его содержимое
    m = re.search(r'([ \t]*)"defines"\s*:\s*\[[^\]]*\]', text)
    if m:
        pad = m.group(1)
        text = (text[:m.start()] + pad +
                _defines_block(defines, pad) + text[m.end():])
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write(text)
        return 'массив defines заменён, остальной текст не тронут'

    # 2) defines нет — вставляем перед известным ключом конфигурации
    mb = re.search(r'([ \t]*)"(browse|cStandard|compilerPath|'
                   r'intelliSenseMode|includePath|forcedInclude|name)"', text)
    if mb:
        pad = mb.group(1)
        text = (text[:mb.start()] + pad + _defines_block(defines, pad) +
                ',\n' + text[mb.start():])
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write(text)
        return 'defines вставлены перед "%s", остальное не тронуто' % mb.group(2)

    sys.exit('В %s не нашёл ни defines, ни известные ключи конфигурации —\n'
             'покажи файл, разберём.' % out_path)


def board_header_defines(trunk, defines):
    """Дефайны из генерённого ralink_board.h — их в CFLAGS не бывает."""
    rb = os.path.join(trunk, 'user/shared/include/ralink_board.h')
    if not os.path.isfile(rb):
        return None
    with open(rb, encoding='utf-8', errors='replace') as f:
        hdr = f.read()
    added = 0
    for name, val in re.findall(
            r'^[ \t]*#[ \t]*define[ \t]+(\w+)(?:[ \t]+(\S.*))?[ \t]*$',
            hdr, re.M):
        if name.startswith('CONFIG_'):
            continue
        v = (val or '').strip()
        if v and not re.fullmatch(r'[\w.()+\-*/ ]*', v):
            continue          # выражения IntelliSense не осилит — пропускаем
        d = name if v in ('', '1') else '%s=%s' % (name, v)
        if d not in defines:
            defines.append(d)
            added += 1
    return added


def make_default_config(root, trunk, compiler, gpioutils):
    """Шаблон c_cpp_properties.json под фактическое дерево."""
    forced = []
    for rel in ('linux-4.4.x/include/generated/autoconf.h',
                'linux-4.4.x/include/linux/ctype.h'):
        if os.path.isfile(os.path.join(trunk, rel)):
            forced.append('${workspaceFolder}/trunk/' + rel)
    if gpioutils:
        forced.append('${workspaceFolder}/trunk/' + gpioutils)
    rb = 'user/shared/include/ralink_board.h'
    if os.path.isfile(os.path.join(trunk, rb)):
        forced.append('${workspaceFolder}/trunk/' + rb)
    if compiler:
        compiler = _ws_path(root, compiler)
    else:
        print('ВНИМАНИЕ: кросс-компилятор не найден — правь compilerPath руками')
        compiler = ('${workspaceFolder}/toolchain-mipsel/toolchain-4.4.x/bin/'
                    'mipsel-linux-uclibc-gcc')
    if not forced:
        forced = ['${workspaceFolder}/trunk/linux-4.4.x/include/linux/ctype.h']
    fstr = ''.join('                "%s"%s\n' % (f, ',' if i < len(forced) - 1 else '')
                   for i, f in enumerate(forced))
    return DEFAULT_CONFIG_T % {'forced': fstr, 'compiler': compiler}


def main():
    global DEFAULT_CONFIG
    trunk = find_trunk()
    root = find_root(trunk)
    kcfg = find_kernel_config(trunk)
    cflags = find_cflags(trunk)
    compiler = detect_compiler(root)
    gpioutils = detect_gpioutils(trunk)
    print('trunk:          %s' % trunk)
    print('корень проекта: %s' % root)
    print('project config: %s' % os.path.join(trunk, '.config'))
    print('kernel .config: %s' % (kcfg or 'НЕ НАЙДЕН (kernel-дефайны будут неполные)'))
    print('cflags.mk:      %s' % (cflags or 'НЕ НАЙДЕН'))
    print('компилятор:     %s' % (compiler or 'НЕ НАЙДЕН'))
    if gpioutils:
        print('gpioutils:      %s' % os.path.join(trunk, gpioutils))

    if not (cflags or '').strip():
        sys.exit('Не нашёл cflags.mk — покажи мне\n'
                 "  find trunk/user -name 'cflags.mk'\nи разберём по живому дереву.")
    if not os.path.isfile(os.path.join(trunk, '.config')):
        sys.exit('trunk/.config не найден — сначала прогони build_firmware_modify,\n'
                 'чтобы конфиг сгенерировался из шаблона.')

    src = ''
    cfl = probe_full(trunk, kcfg, cflags)
    if (cfl or '').strip():
        src = 'оба .config -> Makefile -> board -> cflags.mk'
    else:
        cfl = probe_board(trunk, kcfg, cflags)
        if (cfl or '').strip():
            src = 'оба .config -> board -> cflags.mk (без Makefile)'
        else:
            cfl = probe_minimal(trunk, kcfg, cflags)
            if (cfl or '').strip():
                src = 'оба .config -> cflags.mk (без board.mk)'
    if not (cfl or '').strip():
        sys.exit('Все пробы дали пустые CFLAGS — покажи мне\n'
                 "  sed -n '1,20p' %s\nи разберём по живому файлу." % cflags)

    defines = sorted(set(re.findall(r'(?:^|\s)-D(\S+)', cfl)))
    # макросы с пустым значением (USE_WID_2G=) — мусор для подсветки, дропаем
    defines = [d for d in defines if d.split('=', 1)[-1] != '']

    if 'USE_STORAGE' in defines:
        print('USE_STORAGE найден — условная компиляция учтена')
    else:
        print('ВНИМАНИЕ: USE_STORAGE нет — проверь, есть ли CONFIG_BLK_DEV_SD=y\n'
              'в trunk/linux-4.4.x/.config (тогда волнистость на mdev_sd_main честная)')

    n_hdr = board_header_defines(trunk, defines)
    if n_hdr is not None:
        print('Из ralink_board.h добавлено дефайнов: %d' % n_hdr)
    else:
        print('ВНИМАНИЕ: user/shared/include/ralink_board.h не найден —\n'
              'дефайны платы взяты только из CFLAGS (BOARD_* там должны быть)')

    DEFAULT_CONFIG = make_default_config(root, trunk, compiler, gpioutils)

    vsdir = os.path.join(root, '.vscode')
    os.makedirs(vsdir, exist_ok=True)
    out_path = os.path.join(vsdir, 'c_cpp_properties.json')
    note = write_defines(out_path, defines)

    for d in defines:
        print('  ' + d)
    print('Дефайнов: %d  (источник: %s)' % (len(defines), src))
    print('%s' % note)
    print('Записано: %s' % out_path)


if __name__ == '__main__':
    main()
