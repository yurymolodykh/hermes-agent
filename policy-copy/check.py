import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
POLICY = '## Словарь\n| Запрещено | Принято | Почему |\n| «плохослово» | «хорошо» | запрет |\n'


def load_gate(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def run_imported(gate, document, project, as_json=True):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = gate.run(document, project, as_json)
    data = {}
    try:
        data = json.loads(out.getvalue())
    except Exception:
        pass
    return rc, data, out.getvalue() + err.getvalue()


def foreign_open_counter(gate, foreign_root):
    """Инструментация os.open с разрешением относительных обращений через dir_fd.

    Доказывает отсутствие ФАКТИЧЕСКИХ успешных открытий, попавших в чужой корень:
    для каждого os.open вычисляем целевую абсолютную путь с учётом dir_fd и считаем
    только УСПЕШНЫЕ открытия, разрешившиеся внутрь foreign_root (включая обращения
    через дескрипторы каталогов, а не только абсолютные имена).
    """
    real_open = os.open
    state = {"fdpath": {}, "foreign": 0, "calls": 0}
    foreign_root = os.path.realpath(str(foreign_root))
    prefix = foreign_root + os.sep

    def proc(path, flags, *a, **kw):
        base = None
        df = kw.get("dir_fd")
        if df is not None and df in state["fdpath"]:
            base = state["fdpath"][df]
        resolved = (
            os.path.realpath(os.path.join(base, os.fspath(path)))
            if base is not None
            else os.path.realpath(os.fspath(path))
        )
        state["calls"] += 1
        fd = real_open(path, flags, *a, **kw)  # исключение (напр. ELOOP) НЕ засчитывается
        state["fdpath"][fd] = resolved
        if resolved.startswith(prefix):
            state["foreign"] += 1
        return fd

    return proc, state


def hard_link_swap(src, link):
    """Жёсткая ссылка не перехватывается O_NOFOLLOW; проверяем, что в чужой корень
    не попадаем, если документ подменён жёсткой ссылкой на файл за корнем."""
    try:
        os.link(src, link)
    except OSError:
        return False
    return True


with tempfile.TemporaryDirectory(dir=HERE) as temp:
    base = Path(temp)
    project = base / 'project'
    project.mkdir()
    agents = project / '.agents'
    agents.mkdir()
    policy = agents / 'redpolitika.md'
    policy.write_text(POLICY, encoding='utf-8')
    doc = project / 'doc.txt'
    doc.write_text('Обычный документ.', encoding='utf-8')
    foreign = base / 'foreign'
    foreign.mkdir()
    foreign_policy = foreign / 'redpolitika.md'
    foreign_policy.write_text(POLICY, encoding='utf-8')
    env = dict(os.environ, HOME=str(base / 'home'), PYTHONDONTWRITEBYTECODE='1')

    def run(script, document, root=project, trace=False):
        cmd = [sys.executable, str(HERE / script), str(document), '--json']
        if root is not None:
            cmd += ['--project', str(root)]
        tracefile = base / 'trace'
        if trace:
            cmd = ['strace', '-f', '-e', 'trace=openat', '-o', str(tracefile)] + cmd
        p = subprocess.run(cmd, cwd=base, env=env, capture_output=True, text=True)
        try:
            data = json.loads(p.stdout)
        except json.JSONDecodeError:
            data = {}
        return p.returncode, data, tracefile.read_text() if trace else ''

    def case(name, document, rc, status, expected_policy, root=project, forbidden=None):
        code, data, trace = run('redpolitika_gate.py', document, root, forbidden is not None)
        assert (code, data.get('status'), data.get('policy')) == (rc, status, expected_policy), (name, code, data)
        if forbidden is not None:
            assert str(forbidden) not in trace, (name, trace)
        print(f'{name}: rc={code} status={status} policy={"present" if expected_policy else "none"}')

    print('Сравнение исходной копии и кандидата:')
    for script in ('original.py', 'redpolitika_gate.py'):
        for name, content in [('clean', 'Обычный документ.'), ('violation', 'плохослово')]:
            doc.write_text(content, encoding='utf-8')
            rc, data, _ = run(script, doc)
            print(f'{script} {name}: rc={rc} status={data.get("status", "<нет>")}')
    doc.write_text('Обычный документ.', encoding='utf-8')
    case('clean', doc, 0, 'checked', str(policy))
    doc.write_text('плохослово', encoding='utf-8')
    case('violation', doc, 1, 'conflict', str(policy))
    policy.unlink()
    case('missing', doc, 0, 'policy_missing', None)
    unsupported = project / 'doc.docx'
    unsupported.write_text('fixture', encoding='utf-8')
    case('unsupported', unsupported, 2, 'unsupported_format', None)
    foreign_policy.write_text(POLICY, encoding='utf-8')
    outside = foreign / 'doc.txt'
    outside.write_text('плохослово', encoding='utf-8')
    case('outside', outside, 2, 'outside_project', None, forbidden=foreign_policy)
    policy.symlink_to(foreign_policy)
    case('file-symlink', doc, 0, 'policy_missing', None, forbidden=policy)
    policy.unlink()
    agents.rmdir()
    agents.symlink_to(foreign, target_is_directory=True)
    case('dir-symlink', doc, 0, 'policy_missing', None, forbidden=agents / 'redpolitika.md')
    agents.unlink()
    parent_agents = base / '.agents'
    parent_agents.mkdir()
    parent_policy = parent_agents / 'redpolitika.md'
    parent_policy.write_text(POLICY, encoding='utf-8')
    case('implicit-root', doc, 0, 'policy_missing', None, root=None, forbidden=parent_policy)
    agents.mkdir()
    policy.write_text(POLICY, encoding='utf-8')
    case('implicit-local', doc, 1, 'conflict', str(policy), root=None)

    # ---- подмена ПРАВИЛА: файл политики вне корня, подмена перед открытием ----
    #   (прежний уязвимый кандидат повторно открывал политику по имени: найти ->
    #    прочитать; подмена между ними читала чужую политику)
    gate = load_gate(HERE / 'redpolitika_gate.py', 'gate_candidate')
    real_open = os.open
    opened_foreign = []
    replaced = []

    def swap_open(path, flags, *args, **kwargs):
        if str(path) == str(foreign_policy):
            opened_foreign.append(path)
        if path == 'redpolitika.md' and not replaced:
            policy.unlink()
            policy.symlink_to(foreign_policy)
            replaced.append(True)
        return real_open(path, flags, *args, **kwargs)

    out = io.StringIO()
    with patch.object(gate.os, 'open', side_effect=swap_open), contextlib.redirect_stdout(out):
        rc = gate.run(doc, project, True)
    data = json.loads(out.getvalue())
    assert replaced and not opened_foreign and rc == 0 and data['status'] == 'policy_missing', (rc, data, opened_foreign)
    print('race-file-symlink: rc=0 status=policy_missing foreign_open=0')
    policy.unlink()

    # ---- подмена ДОКУМЕНТА: документ читался прежним уязвимым кандидатом дважды по
    #      имени (документ_text + повторный read_text) и выдавал конфликт с чужим словом;
    #      новый кандидат читает документ ровно один раз дескрипторным обходом от корня
    #      и даёт document_unreadable с нулём успешных чужих открытий.
    #      Локальная политика запрещает «чужоеслово»; чужой файл/каталог его содержит.
    swap_policy_txt = '## Словарь\n| Запрещено | Принято | Почему |\n| «чужоеслово» | «хорошо» | запрет |\n'
    pswap = base / 'pswap'
    (pswap / '.agents').mkdir(parents=True)
    (pswap / '.agents' / 'redpolitika.md').write_text(swap_policy_txt, encoding='utf-8')
    swap_doc = pswap / 'doc.txt'
    swap_doc.write_text('Обычный документ.', encoding='utf-8')
    (foreign / 'foreign.txt').write_text('Обычный текст чужоеслово.', encoding='utf-8')
    foreign_sub = foreign / 'sub'
    foreign_sub.mkdir()
    (foreign_sub / 'doc.txt').write_text('Обычный текст чужоеслово.', encoding='utf-8')

    sub = pswap / 'sub'
    sub.mkdir()
    sub_doc = sub / 'doc.txt'
    sub_doc.write_text('Обычный документ.', encoding='utf-8')
    document = swap_doc
    project_root = pswap
    foreign_target = 'foreign.txt'

    def document_swap_case(name, make_swap, restore):
        results = {}
        for label, mod_path, expect_foreign in [
            ('vulnerable', HERE / 'original.py', True),   # red
            ('new', HERE / 'redpolitika_gate.py', False),  # green
        ]:
            restore()
            g = load_gate(mod_path, label)
            make_swap()
            # счётчик создаётся ДО прогона и подключается активным на время исполнения:
            # каждое os.open (через модуль os) проходит через proc -> st['calls']/['foreign']
            # считают реальные открытия. Кандидат читает документ дескрипторным обходом через
            # os.open (dir_fd), поэтому calls>0 доказывает живость счётчика; прежний уязвимый
            # скрипт читает через pathlib (не os.open), его чужое чтение доказывается
            # поведенческим foreign_read.
            proc, st = foreign_open_counter(g, foreign)
            with patch('os.open', side_effect=proc):
                rc, data, rendered = run_imported(g, document, project_root)
            foreign_read = foreign_target in rendered  # уязвимый кандидат читает и печатает чужой путь/содержимое
            if label == 'new':
                assert st['calls'] > 0, (label, 'counter never executed', st)
                assert rc == 2 and data.get('status') == 'document_unreadable', (label, rc, data)
                assert st['foreign'] == 0, (label, 'successful foreign open', st)
                assert not foreign_read, (label, 'foreign content read')
            else:
                assert foreign_read, (label, 'expected vulnerable read of foreign content')
            results[label] = (rc, data.get('status'), st['calls'], st['foreign'], foreign_read)
        n = results['new']
        v = results['vulnerable']
        print(f'{name}: new=document_unreadable calls={n[2]} foreign={n[3]} '
              f'(green); vulnerable calls={v[2]} foreign={v[3]} foreign_read={v[4]} (red)')

    # файл-подмена: pswap/doc.txt -> ссылка на foreign/foreign.txt (чужоеслово внутри)
    def swap_file():
        swap_doc.unlink()
        swap_doc.symlink_to(foreign / 'foreign.txt')

    def restore_file():
        if swap_doc.is_symlink():
            swap_doc.unlink()
        swap_doc.write_text('Обычный документ.', encoding='utf-8')

    document_swap_case('doc-file-swap', swap_file, restore_file)

    # каталог-подмена: промежуточный каталог pswap/sub -> ссылка на чужой каталог
    def swap_dir():
        sub_doc.unlink()
        sub.rmdir()
        sub.symlink_to(foreign_sub, target_is_directory=True)

    def restore_dir():
        if sub.is_symlink():
            sub.unlink()
            sub.mkdir()
            sub_doc.write_text('Обычный документ.', encoding='utf-8')

    document = sub_doc
    foreign_target = os.sep.join(['foreign', 'sub'])
    document_swap_case('doc-dir-swap', swap_dir, restore_dir)

    print('Все утверждения выполнены.')

