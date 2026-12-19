import json, os, subprocess, sys, tempfile
from pathlib import Path

script = Path(__file__).with_name('redpolitika_gate.py')
with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
    base = Path(tmp)
    root = base / 'project'; root.mkdir()
    (root / '.agents').mkdir()
    policy = root / '.agents' / 'redpolitika.md'
    policy.write_text('## Словарь\n| Запрещено | Принято | Почему |\n| «плохослово» | «хорошо» | запрет |\n', encoding='utf-8')
    env = dict(os.environ, HOME=str(base / 'home'), PYTHONDONTWRITEBYTECODE='1')
    for name, suffix, content, exists in [('clean','.txt','Обычный документ.',True), ('violation','.txt','плохослово',True), ('missing','.txt','Обычный документ.',False), ('unsupported','.docx','not a docx',True)]:
        doc = root / (name + suffix); doc.write_text(content, encoding='utf-8')
        if not exists: policy.rename(policy.with_suffix('.bak'))
        p = subprocess.run([sys.executable,str(script),str(doc),'--project',str(root),'--json'],capture_output=True,text=True,env=env)
        try:
            data=json.loads(p.stdout); status=data.get('status', '<нет>'); report=data.get('report_line'); findings=len(data.get('findings', []))
        except json.JSONDecodeError:
            status='<нет JSON>'; report=p.stderr.strip(); findings=0
        print(f'{name}: rc={p.returncode}; status={status}; findings={findings}; report={report}')
        if not exists: policy.with_suffix('.bak').rename(policy)
    foreign=base/'other'; foreign.mkdir(); doc=foreign/'document.txt'; doc.write_text('Обычный документ.',encoding='utf-8')
    p=subprocess.run([sys.executable,str(script),str(doc),'--project',str(root),'--json'],capture_output=True,text=True,env=env)
    try: data=json.loads(p.stdout); status=data.get('status','<нет>'); report=data.get('report_line')
    except json.JSONDecodeError: status='<нет JSON>'; report=p.stderr.strip()
    print(f'outside: rc={p.returncode}; status={status}; report={report}')
