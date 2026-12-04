import datetime as dt
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import xml.etree.ElementTree as ET
import json
import sqlite3
from contextlib import closing
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('boss', Path(__file__).with_name('boss_recent_contacts.py'))
boss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boss)


def list_xml(items, offset=0):
    rows = []
    for index, item in enumerate(items):
        name, stamp = item
        y = 100+index*200+offset
        rows.append(f'<node bounds="[0,{y}][1000,{y+200}]"><node resource-id="x/tv_name" text="{name}" bounds="[80,{y+20}][250,{y+60}]"/><node resource-id="x/tv_position" text="{name}公司 | 客户端"/><node resource-id="x/tv_time" text="18K"/><node resource-id="x/tv_msg" text="你好"/><node resource-id="x/tv_time_v2" text="{stamp}" bounds="[800,{y+130}][950,{y+170}]"/></node>')
    return ET.fromstring('<hierarchy><node resource-id="x/contact_vp_root"/><node resource-id="x/recyclerView" bounds="[0,100][1000,2100]">'+''.join(rows)+'</node></hierarchy>')


class ReplayScanner(boss.Scanner):
    """Replay actual BOSS-shaped XML while replacing only device transport."""
    def __init__(self, folder, pages, jump_after_chat=False):
        super().__init__(SimpleNamespace(output=folder,max_pages=40,screenshots=False,adb=None,serial=None,resume=False,database=None,document_id=None))
        self.today = dt.date(2026,12,4)
        self.cutoff = dt.date(2026,12,2)
        self.replay = pages
        self.cursor = 0
        self.read_names = []
        self.jump_after_chat = jump_after_chat

    def rewind_list(self):
        self.cursor = 0
        root = self.snapshot()
        rows, area = boss.contact_list(root)
        return root,rows,area

    def snapshot(self, **kwargs):
        return self.replay[self.cursor]

    def swipe(self, area, down=False, fraction=.35):
        self.cursor = max(0,min(len(self.replay)-1,self.cursor+(-1 if down else 1)))

    def read_chat(self, row):
        self.read_names.append(row['hr'])
        if self.jump_after_chat:
            self.cursor = max(0,self.cursor-1)
        result = self.fallback_row(row,'已核对岗位卡片')
        result['job'] = row['hr']+'正式岗位'
        return result

class BossTests(unittest.TestCase):
    def test_complete_script_exports_and_resume_retries_only_failed_jobs(self):
        pages=[list_xml([('A','20:52'),('B','星期三'),('C','星期二')])]
        with tempfile.TemporaryDirectory() as folder:
            database=Path(folder)/'career.sqlite'
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute('CREATE TABLE knowledge_documents(id TEXT PRIMARY KEY,category TEXT,title TEXT,content TEXT,created_at TEXT,updated_at TEXT)')
            scanner=ReplayScanner(folder,pages)
            scanner.args.database=str(database)
            scanner.run_command=lambda *a,**k:'List of devices attached\nTESTPHONE device product:test\n'
            scanner.adb=lambda *a,**k:'2026-12-04'
            with patch.object(boss,'find_adb',return_value='fake-adb'), patch('builtins.print'), patch.object(boss.tempfile,'gettempdir',return_value=folder):
                exit_code = scanner.run()
                self.assertEqual(exit_code,0,scanner.message)
            status=json.loads((Path(folder)/'status.json').read_text(encoding='utf-8'))
            self.assertEqual(status['state'],'completed')
            self.assertEqual(status['discovered'],2)
            self.assertEqual(status['pending'],0)
            self.assertEqual(status['dateCounts']['2026-12-02'],1)
            with closing(sqlite3.connect(database)) as connection:
                self.assertIsNotNone(connection.execute('SELECT content FROM knowledge_documents WHERE id=?',(status['documentId'],)).fetchone())
            result=json.loads((Path(folder)/'result.json').read_text(encoding='utf-8'))
            result['rows'][1]['verification']='岗位待核对：测试重试'
            boss.atomic_json(Path(folder)/'result.json',result)
            resumed=ReplayScanner(folder,pages)
            resumed.args.resume=True
            resumed.run_command=scanner.run_command
            resumed.adb=scanner.adb
            with patch.object(boss,'find_adb',return_value='fake-adb'),patch('builtins.print'),patch.object(boss.tempfile,'gettempdir',return_value=folder):
                exit_code = resumed.run()
                self.assertEqual(exit_code,0,resumed.message)
            self.assertEqual(resumed.read_names,['B'])

    def test_failed_resume_preflight_preserves_original_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            original=dict(version=2,serial='OTHER',endDate='2026-12-03',rows=[dict(important='keep')])
            boss.atomic_json(Path(folder)/'result.json',original)
            scanner=ReplayScanner(folder,[list_xml([('A','20:52')])])
            scanner.args.resume=True
            scanner.checkpoint_writable=False
            scanner.run_command=lambda *a,**k:'TESTPHONE device\n'
            scanner.adb=lambda *a,**k:'2026-12-04'
            with patch.object(boss,'find_adb',return_value='fake-adb'),patch('builtins.print'),patch.object(boss.tempfile,'gettempdir',return_value=folder):
                self.assertEqual(scanner.run(),1)
            self.assertEqual(json.loads((Path(folder)/'result.json').read_text(encoding='utf-8')),original)

    def test_full_workflow_keeps_recent_contacts_before_boundary(self):
        pages=[list_xml([('A','20:52'),('B','昨天 17:20'),('C','昨天 17:18')]),
               list_xml([('C','昨天 17:18'),('D','昨天 17:06'),('E','昨天 16:47')]),
               list_xml([('E','昨天 16:47'),('F','星期三'),('G','星期二')]),
               list_xml([('G','星期二'),('H','星期二'),('I','星期一')]),
               list_xml([('I','星期一'),('J','星期一'),('K','11/29')])]
        with tempfile.TemporaryDirectory() as folder:
            scanner=ReplayScanner(folder,pages,jump_after_chat=True)
            scanner.collect_manifest()
            self.assertTrue(scanner.coverage['complete'])
            self.assertEqual([r['hr'] for r in scanner.manifest],list('ABCDEF'))
            self.assertEqual(len(scanner.coverage['boundaryPages']),1)
            self.assertEqual(scanner.cursor,2, 'Stop on the first boundary viewport; no older page is visited')
            self.assertEqual(scanner.coverage['boundary']['date'],'2026-12-01')
            scanner.enrich_manifest()
            self.assertCountEqual(scanner.read_names,list('ABCDEF'))
            self.assertEqual(len(scanner.rows),6)

    def test_overscroll_is_reversed_before_accepting_new_page(self):
        pages=[list_xml([('A','20:52'),('B','昨天')]),list_xml([('B','昨天'),('C','星期三')]),list_xml([('D','星期二'),('E','星期一')])]
        with tempfile.TemporaryDirectory() as folder:
            scanner=ReplayScanner(folder,pages)
            rows,area=boss.contact_list(pages[0])
            calls=[]
            def jump(area,down=False,fraction=.35):
                calls.append(down)
                scanner.cursor = 1 if down else 2
            scanner.swipe=jump
            _,following,_=scanner.advance_list(rows,area)
            self.assertEqual(calls,[False,True])
            self.assertEqual([r['hr'] for r in following],['B','C'])

    def test_unknown_date_and_page_limit_never_claim_complete(self):
        with tempfile.TemporaryDirectory() as folder:
            scanner=ReplayScanner(folder,[list_xml([('A','未知时间'),('B','20:52')])])
            with self.assertRaisesRegex(RuntimeError,'无法判断日期'):
                scanner.collect_manifest()
            self.assertFalse(scanner.coverage['complete'])
            self.assertTrue((Path(folder)/'manifest.json').exists())

    def test_boundary_page_never_triggers_an_extra_swipe(self):
        with tempfile.TemporaryDirectory() as folder:
            scanner=ReplayScanner(folder,[list_xml([('A','昨天 17:06'),('B','星期三'),('C','星期二')]),list_xml([('C','星期二'),('D','11月23日')])])
            def forbidden_swipe(*args,**kwargs):
                self.fail('The date boundary was already visible; scrolling is forbidden')
            scanner.swipe=forbidden_swipe
            scanner.collect_manifest()
            self.assertEqual([r['hr'] for r in scanner.manifest],['A','B'])
            self.assertTrue(scanner.coverage['complete'])

    def test_unsorted_dates_stop_without_claiming_complete(self):
        with tempfile.TemporaryDirectory() as folder:
            scanner=ReplayScanner(folder,[list_xml([('A','星期二'),('B','昨天 17:06')])])
            with self.assertRaisesRegex(RuntimeError,'日期顺序矛盾'):
                scanner.collect_manifest()
            self.assertFalse(scanner.coverage['complete'])

    def test_cancellation_keeps_manifest_and_blocks_phone_actions(self):
        with tempfile.TemporaryDirectory() as folder:
            scanner=ReplayScanner(folder,[list_xml([('A','20:52')])])
            (Path(folder)/'cancel').write_text('stop')
            with self.assertRaises(boss.Cancelled):
                scanner.collect_manifest()

    def test_time_is_today_and_salary_is_not_a_date(self):
        today = dt.date(2026, 12, 4)
        for label in ['20:52', '20：52', '09:05', '刚刚', '3分钟前']:
            self.assertEqual(boss.parse_contact_date(label, today), today)
        for label in ['18-23K·16薪', '', '99:88', '12/40', '未读']:
            self.assertIsNone(boss.parse_contact_date(label, today))

    def test_dates_include_year_boundary(self):
        today = dt.date(2027, 1, 1)
        for label, expected in [('昨天', dt.date(2026,12,31)), ('前天 18:33', dt.date(2026,12,30)),
                                ('12月31日', dt.date(2026,12,31)), ('12/31',dt.date(2026,12,31)),
                                ('2026-12-30',dt.date(2026,12,30)), ('星期四',dt.date(2026,12,31))]:
            self.assertEqual(boss.parse_contact_date(label, today), expected)

    def test_observed_ui_reads_bottom_right_time_and_ignores_notifications(self):
        def row(name, position):
            return f'<node bounds="[0,100][1000,300]"><node resource-id="x/tv_name" text="{name}" bounds="[50,120][200,160]"/>' + (f'<node resource-id="x/tv_position" text="{position}"/>' if position else '') + '<node resource-id="x/tv_time" text="18-23K·16薪"/><node resource-id="x/tv_time_v2" text="20:52" bounds="[800,220][950,270]"/></node>'
        root = ET.fromstring('<hierarchy><node resource-id="x/contact_vp_root"/><node resource-id="x/recyclerView" bounds="[0,100][1000,2000]">' + row('张女士','虎牙 | Java') + row('公司 发布了新职位','') + '</node></hierarchy>')
        rows, _ = boss.contact_list(root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['company'], '虎牙')
        self.assertEqual(rows[0]['timeLabel'], '20:52')
        self.assertEqual(rows[0]['salary'], '18-23K·16薪')

    def test_missing_card_is_explicit_and_return_to_list_is_guaranteed(self):
        with tempfile.TemporaryDirectory() as folder:
            scanner = boss.Scanner(SimpleNamespace(output=folder, adb=None))
            root = ET.fromstring('<hierarchy><node resource-id="x/editText_with_scrollbar"/><node resource-id="x/tv_title" text="张女士"/><node resource-id="x/mRecycleView" bounds="[0,500][1000,2000]"/></hierarchy>')
            scanner.adb = lambda *a, **k: ''
            scanner.snapshot = lambda **kw: root
            scanner.swipe = lambda *a, **kw: None
            returned = []
            scanner.return_list = lambda: returned.append(True)
            row = dict(hr='张女士',company='虎牙',listRole='Java',timeLabel='20:52',preview='测试',salary='18K',x=500,y=400,contactDate='2026-12-04')
            result = scanner.read_chat(row)
            self.assertEqual(returned, [True])
            self.assertIn('需核对', result['verification'])
            self.assertEqual(result['job'], 'Java')

    def test_output_is_a_real_knowledge_table_with_partial_status(self):
        with tempfile.TemporaryDirectory() as folder:
            scanner = boss.Scanner(SimpleNamespace(output=folder, adb=None))
            scanner.message = '已停止，部分结果'
            scanner.rows = [dict(contactDate='2026-12-04',timeLabel='20:52',company='虎牙',job='客户端开发',hr='张女士',salary='18K',location='广州',requirements='本科',verification='已核对',preview='a | b',jd='职责\n开发')]
            scanner.write_documents()
            result = json.loads((Path(folder)/'result.json').read_text(encoding='utf-8'))
            doc = json.loads(result['content'])
            table = next(n for n in doc['doc']['content'] if n['type']=='table')
            self.assertEqual(len(table['content']), 2)
            self.assertIn('已停止', result['content'])
            self.assertIn('a | b', (Path(folder)/'沟通岗位汇总.md').read_text(encoding='utf-8'))

    def test_script_imports_without_frontend_and_preserves_user_edits(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            database = folder/'career.sqlite'
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute('CREATE TABLE knowledge_documents(id TEXT PRIMARY KEY,category TEXT,title TEXT,content TEXT,created_at TEXT,updated_at TEXT)')
            boss.atomic_json(folder/'status.json',dict(state='completed',message='完成'))
            boss.atomic_json(folder/'result.json',dict(rows=[{}],title='BOSS 沟通',category='求职记录/BOSS沟通',content='岗位表'))
            self.assertEqual(boss.save_to_knowledge(folder,database,'boss-test'),'boss-test')
            with closing(sqlite3.connect(database)) as connection, connection:
                self.assertEqual(connection.execute('SELECT content FROM knowledge_documents').fetchone()[0],'岗位表')
                connection.execute("UPDATE knowledge_documents SET content='用户修改'")
            boss.save_to_knowledge(folder,database,'boss-test')
            with closing(sqlite3.connect(database)) as connection, connection:
                self.assertEqual(connection.execute('SELECT COUNT(*),content FROM knowledge_documents').fetchone(),(1,'用户修改'))
            self.assertEqual(json.loads((folder/'status.json').read_text(encoding='utf-8'))['documentId'],'boss-test')


if __name__ == '__main__':
    unittest.main()
