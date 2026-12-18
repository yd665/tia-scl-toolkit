#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""p012_unit_test.py -- 2026-12-16 P0-P2 新增能力回归测试（不连 TIA）。

覆盖：
  * scaffold 默认非优化 DB + db_offsets.py 地址表 / 优化 DB 拒绝 / --check-xml
  * analyze_refs.py 调用图（含 DB 成员调用）、状态机
  * check_scl.py E9/E10/E11、OB 汇总、--xml XML 预检
  * diff_blocks.py 同名块规范化 SCL 内容 diff
  * render_doc.py Markdown/Mermaid + LAD XML 基本网络框图
  * lib_search.py / lib_extract.py 轻量组件库
  * comment_table.py 导出 / dry-run / apply 备份
  * io_audit.py --xlsx 与三份 CSV

用法：python tests/p012_unit_test.py
临时文件：tests/_tmp_p012（运行前后清理）
"""
from __future__ import annotations

import csv
import json
import shutil
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCRIPTS = ROOT / 'scripts'
TMP = HERE / '_tmp_p012'
PY = sys.executable

passed = 0
failed = 0
failures: list[str] = []


def run(script: str, args: list[str], expect: int | tuple[int, ...] = 0,
        cwd: Path | None = None):
    cmd = [PY, str(SCRIPTS / script)] + [str(a) for a in args]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                       errors='replace', cwd=str(cwd) if cwd else None)
    exp = (expect,) if isinstance(expect, int) else expect
    if p.returncode not in exp:
        raise AssertionError(
            f'{script} {" ".join(map(str, args))}\n期望退出码 {exp}，实际 {p.returncode}\n'
            f'STDOUT:\n{p.stdout[-2500:]}\nSTDERR:\n{p.stderr[-1500:]}')
    return p


def check(name: str, fn):
    global passed, failed
    try:
        fn()
        passed += 1
        print(f'  [PASS] {name}')
    except Exception as e:  # noqa: BLE001
        failed += 1
        failures.append(f'{name}: {e}')
        print(f'  [FAIL] {name}: {e}')


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def test_scaffold_and_db():
    out = TMP / 'scaffold'
    spec = ROOT / 'assets' / 'project_spec_example.json'
    run('scaffold.py', [spec, '-o', out, '--force'])
    texts = []
    for p in out.rglob('*.scl'):
        texts.append(p.read_text(encoding='utf-8', errors='replace'))
    alltxt = '\n'.join(texts)
    assert alltxt.count("S7_Optimized_Access := 'FALSE'") >= 5, 'FALSE 数量偏少'
    ob_txt = (out / '90_OB_Main.scl').read_text(encoding='utf-8')
    assert "S7_Optimized_Access := 'TRUE'" in ob_txt, 'S7-1200 的 OB 必须是优化访问'
    # 非优化属性只应出现在 DB/UDT/FB/FC 上，不能把 DB 改回 TRUE
    import re
    for p in out.rglob('*.scl'):
        t = p.read_text(encoding='utf-8')
        for m in re.finditer(r'(?is)\b(DATA_BLOCK|TYPE)\b[^\n]*\n[^\n]*S7_Optimized_Access\s*:=\s*\'?(TRUE|FALSE)', t):
            assert m.group(2).upper() == 'FALSE', f'{p.name} 中 DB/UDT 仍为优化访问'
    dbo = TMP / 'db_layout'
    run('db_offsets.py', [out, '--out', dbo, '--db-number', 'DB_IO=11'])
    csv_txt = (dbo / 'db_layout.csv').read_text(encoding='utf-8-sig')
    assert 'SymbolPath,S7Address,ByteOffset,BitOffset,SizeBits,DataType,StartValue,Comment' in csv_txt
    assert 'DB11.DBX0.0' in csv_txt, '未指定 DB 号映射后应出现 DB11.DBX0.0'
    assert (dbo / 'db_layout.md').exists() and (dbo / 'db_layout.json').exists()
    # 优化 DB 拒绝
    opt = TMP / 'opt'
    write(opt / 'DB_Opt.db', '''DATA_BLOCK "DB_Opt"
{ S7_Optimized_Access := 'TRUE' }
VERSION : 0.1
   STRUCT
      A : Bool;
   END_STRUCT
END_DATA_BLOCK
''')
    p = run('db_offsets.py', [opt], expect=1)
    assert '优化访问' in (p.stdout + p.stderr)
    # --check-xml：合成标准访问 DB XML
    std = TMP / 'std'
    write(std / 'DB_Test.db', '''DATA_BLOCK "DB_Test"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   STRUCT
      A : Bool;
      B : Int;
   END_STRUCT
END_DATA_BLOCK
''')
    xml = TMP / 'DB_Test.xml'
    write(xml, '''<?xml version="1.0"?>
<Document><SW.Blocks.GlobalDB Name="DB_Test"><Member Name="A" Offset="0"/><Member Name="B" Offset="2"/></SW.Blocks.GlobalDB></Document>
''')
    p = run('db_offsets.py', [std, '--db-number', 'DB_Test=5', '--check-xml', xml])
    assert '对比 2 个 Member' in p.stdout and '不一致 0 个' in p.stdout


def test_analyze_refs():
    out = TMP / 'refs_sample'
    run('analyze_refs.py', [HERE / 'fixtures' / 'sample_project', '--out', out])
    data = json.loads((out / 'refs.json').read_text(encoding='utf-8'))['data']
    edges = {(c['caller'], c['callee']) for c in data['calls']}
    for target in ('FB_Motor', 'FB_Valve', 'FB_Cylinder'):
        assert ('FC_DeviceCycle', target) in edges, f'缺少 DB 成员调用边到 {target}'
    assert 'refs_report.md' in {p.name for p in out.iterdir()}
    # 状态机
    sm_dir = TMP / 'stateproj'
    write(sm_dir / 'FB_State.scl', '''FUNCTION_BLOCK "FB_State"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   VAR
      Step : Int := 10;
   END_VAR
BEGIN
   CASE #Step OF
      10:
         #Step := 20;
      20:
         #Step := 30;
      30:
         #Step := 10;
      ELSE
         #Step := 10;
   END_CASE;
END_FUNCTION_BLOCK
''')
    out2 = TMP / 'refs_state'
    run('analyze_refs.py', [sm_dir, '--out', out2])
    d2 = json.loads((out2 / 'refs.json').read_text(encoding='utf-8'))['data']
    assert len(d2.get('stateMachines', [])) == 1
    assert 'stateDiagram' in d2['stateMachines'][0]['mermaid']


def test_check_scl_new_rules():
    # E9 CASE 状态机死端
    d9 = TMP / 'e9'
    write(d9 / 'FB_State.scl', '''FUNCTION_BLOCK "FB_State"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   VAR
      Step : Int := 10;
   END_VAR
BEGIN
   CASE #Step OF
      10:
         #Step := 20;
      20:
         ;
      30:
         #Step := 10;
   END_CASE;
END_FUNCTION_BLOCK
''')
    p = run('check_scl.py', [d9], expect=1)
    assert '[E9]' in p.stdout and '分支 20' in p.stdout
    # E10 跨 OB 共写
    d10 = TMP / 'e10'
    write(d10 / 'DB_IO.db', '''DATA_BLOCK "DB_IO"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   STRUCT
      Cmd : Bool;
   END_STRUCT
END_DATA_BLOCK
''')
    write(d10 / 'OB_Main.scl', '''ORGANIZATION_BLOCK "OB_Main"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
BEGIN
   "DB_IO".Cmd := TRUE;
END_ORGANIZATION_BLOCK
''')
    write(d10 / 'OB_Cyclic.scl', '''//@ob-type CyclicInterrupt
ORGANIZATION_BLOCK "OB_Cyclic"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
BEGIN
   "DB_IO".Cmd := FALSE;
END_ORGANIZATION_BLOCK
''')
    p = run('check_scl.py', [d10, '--json'], expect=1)
    data = json.loads(p.stdout)
    assert any(e['level'] == 'E10' for e in data['errors']), '未报 E10'
    assert data.get('ob_classes'), 'JSON 缺少 OB 汇总'
    # E11 块号重复
    d11 = TMP / 'e11'
    write(d11 / 'A.scl', '''//@block-number 10
FUNCTION_BLOCK "FB_A"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
BEGIN
END_FUNCTION_BLOCK
''')
    write(d11 / 'B.scl', '''//@block-number 10
FUNCTION_BLOCK "FB_B"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
BEGIN
END_FUNCTION_BLOCK
''')
    p = run('check_scl.py', [d11, '--json'], expect=1)
    data = json.loads(p.stdout)
    assert any(e['level'] == 'E11' for e in data['errors']), '未报 E11'
    assert data.get('block_numbers', {}).get('FB_A') == 10
    # --xml 预检：良构 + 良构失败
    xml_ok = TMP / 'xml_ok'
    write(xml_ok / 'fragment.xml', '<StructuredText/>')
    good_dir = TMP / 'xml_src'
    good_dir.mkdir(exist_ok=True)
    write(good_dir / 'FB_X.scl', '''FUNCTION_BLOCK "FB_X"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
BEGIN
END_FUNCTION_BLOCK
''')
    p = run('check_scl.py', [good_dir, '--xml', xml_ok])
    assert 'PASS' in p.stdout and 'RESULT' in p.stdout
    bad_xml = TMP / 'xml_bad'
    write(bad_xml / 'broken.xml', '<root><a></root>')
    p = run('check_scl.py', [good_dir, '--xml', bad_xml], expect=1)
    assert 'not well-formed' in p.stdout


def test_diff_content_and_render():
    d = TMP / 'diff_content'
    src = d / 'src'
    psrc = d / 'psrc'
    body = '''FUNCTION_BLOCK "FB_A"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   VAR_INPUT
      X : Int;
   END_VAR
   VAR_OUTPUT
      Y : Int;
   END_VAR
BEGIN
   #Y := #X + 1;
END_FUNCTION_BLOCK
'''
    write(src / 'FB_A.scl', body)
    # 空白/大小写不同，规范化后应相同
    write(psrc / 'FB_A.scl', body.replace('#Y := #X + 1;', '#y  :=  #x + 1  ;'))
    js = d / 'blocks.json'
    write(js, json.dumps({'project': 'tmp', 'plcName': 'PLC_1', 'blocks': [
        {'name': 'FB_A', 'kind': 'FunctionBlock', 'props': {'Number': '2'}}]}))
    rep = d / 'rep_same'
    p = run('diff_blocks.py', ['--from-json', js, '--src', src, '--project-src', psrc,
                               '--report', rep])
    assert '规范化后逐行相同' in p.stdout and '有差异 0' in p.stdout
    write(psrc / 'FB_A.scl', body.replace('#Y := #X + 1;', '#Y := #X + 2;'))
    rep2 = d / 'rep_changed'
    p = run('diff_blocks.py', ['--from-json', js, '--src', src, '--project-src', psrc,
                               '--report', rep2])
    assert '有差异 1' in p.stdout and '+1 / -1' in p.stdout and '#y:=#x + 2' in p.stdout
    # render_doc：SCL 工程 + 合成 LAD XML
    rd = TMP / 'render'
    run('render_doc.py', [HERE / 'fixtures' / 'sample_project', '--out', rd])
    md = (rd / 'project_doc.md').read_text(encoding='utf-8')
    assert 'flowchart LR' in md and '```mermaid' in md and 'DB_Raw' in md
    lad_dir = TMP / 'ladproj'
    write(lad_dir / 'LAD_Test.xml', '''<?xml version="1.0" encoding="UTF-8"?>
<Document>
  <SW.Blocks.CompileUnit ID="0">
    <AttributeList><Number>1</Number><Title>Start</Title></AttributeList>
    <NetworkSource>
      <FlgNet xmlns="http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v5">
        <Parts><Part UId="21" Name="Contact"/></Parts>
        <AccessList><Access Scope="GlobalVariable" UId="27"><Symbol><Component Name="I0.0"/></Symbol></Access></AccessList>
        <Wires><Wire><Powerrail/><NameCon UId="21" Name="in"/></Wire><Wire><IdentCon UId="27"/><NameCon UId="21" Name="operand"/></Wire></Wires>
      </FlgNet>
    </NetworkSource>
  </SW.Blocks.CompileUnit>
</Document>
''')
    rd2 = TMP / 'render_lad'
    run('render_doc.py', [lad_dir, '--out', rd2])
    md2 = (rd2 / 'project_doc.md').read_text(encoding='utf-8')
    assert 'LAD 块' in md2 and '网络 1' in md2 and 'flowchart LR' in md2


def test_library():
    run('lib_search.py', ['rebuild'])
    p = run('lib_search.py', ['list'])
    assert 'fb-pid' in p.stdout and 'hmi-map' in p.stdout
    p = run('lib_search.py', ['card', 'fb-pid'])
    assert 'FB_PID' in p.stdout and 'Kp' in p.stdout and '静态' in p.stdout
    out = TMP / 'lib_extract'
    run('lib_extract.py', ['--id', 'fb-pid', '--out', out, '--force'])
    assert (out / 'FB_PID.scl').exists() and (out / '_lib_manifest.json').exists()
    man = json.loads((out / '_lib_manifest.json').read_text(encoding='utf-8'))
    assert man['components'] == ['fb-pid'] and not man['missingDependencies']
    p = run('lib_search.py', ['compare', '--project', HERE / 'fixtures' / 'sample_project',
                              '--json'])
    data = json.loads(p.stdout)
    assert data['counts']['missing'] >= 3 and 'rows' in data


def test_comment_table():
    src = TMP / 'comment_src'
    shutil.copytree(HERE / 'fixtures' / 'sample_project', src)
    out = TMP / 'comment_out'
    run('comment_table.py', ['export', src, '--out', out])
    csvp = out / 'comments.csv'
    rows = list(csv.DictReader(csvp.open(encoding='utf-8-sig', newline='')))
    assert rows and (out / 'comment_report.json').exists()
    target_row = next(r for r in rows if r['Comment'])
    target_file = src / target_row['File']
    before = target_file.read_text(encoding='utf-8')
    target_row['Comment'] = 'P012 测试回写注释'
    with csvp.open('w', encoding='utf-8-sig', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    p = run('comment_table.py', ['apply', csvp, '--src', src])
    assert 'DRY-RUN' in p.stdout
    assert target_file.read_text(encoding='utf-8') == before, 'dry-run 不应改源文件'
    p = run('comment_table.py', ['apply', csvp, '--src', src, '--apply'])
    assert 'APPLY' in p.stdout
    assert 'P012 测试回写注释' in target_file.read_text(encoding='utf-8')
    backups = list(src.glob('_comment_backup_*'))
    assert backups, '缺少回写备份目录'
    rep = json.loads((out / 'comment_apply_report.json').read_text(encoding='utf-8'))
    assert rep['linesChanged'] >= 1


def test_io_xlsx():
    out = TMP / 'io_xlsx'
    specs = HERE / 'fixtures' / 'io_spec'
    p = run('io_audit.py', ['--from-json', specs / 'probe1214c.json',
                            '--spec', specs / 'bad_spec.json', '--report', out,
                            '--xlsx'], expect=1)
    for fn in ('io-list.xlsx', 'address-conflicts.csv',
               'tags-without-hardware.csv', 'hardware-without-tags.csv'):
        assert (out / fn).exists(), f'缺少 {fn}'
    with zipfile.ZipFile(out / 'io-list.xlsx') as z:
        names = set(z.namelist())
        assert '[Content_Types].xml' in names and 'xl/workbook.xml' in names
        assert 'xl/worksheets/sheet5.xml' in names
        for nm in names:
            if nm.endswith('.xml') or nm.endswith('.rels'):
                ET.fromstring(z.read(nm))
    with open(out / 'tags-without-hardware.csv', encoding='utf-8-sig', newline='') as fh:
        tags = list(csv.DictReader(fh))
    with open(out / 'address-conflicts.csv', encoding='utf-8-sig', newline='') as fh:
        conflicts = list(csv.DictReader(fh))
    with open(out / 'hardware-without-tags.csv', encoding='utf-8-sig', newline='') as fh:
        hw = list(csv.DictReader(fh))
    assert len(tags) == 8, f'tags-without-hardware 应为 8，实际 {len(tags)}'
    assert len(conflicts) == 5, f'address-conflicts 应为 5，实际 {len(conflicts)}'
    assert len(hw) == 21, f'hardware-without-tags 应为 21，实际 {len(hw)}'


def main() -> int:
    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir(parents=True, exist_ok=True)
    print('P0-P2 新增能力回归测试')
    check('scaffold 非优化默认 + db_offsets 地址表/拒绝优化 DB/XML 校验', test_scaffold_and_db)
    check('analyze_refs 调用图（DB 成员）与状态机', test_analyze_refs)
    check('check_scl E9/E10/E11 + OB 汇总 + --xml 预检', test_check_scl_new_rules)
    check('diff_blocks 规范化内容 diff + render_doc/LAD XML', test_diff_content_and_render)
    check('轻量组件库 lib_search / lib_extract', test_library)
    check('comment_table 导出/dry-run/apply 备份', test_comment_table)
    check('io_audit --xlsx + 三份 CSV', test_io_xlsx)
    shutil.rmtree(TMP, ignore_errors=True)
    print(f'\n结果：{passed} 通过 / {failed} 失败')
    if failures:
        print('\n失败项：')
        for f in failures:
            print(' - ' + f)
    return 0 if failed == 0 else 1


if __name__ == '__main__':
    sys.exit(main())