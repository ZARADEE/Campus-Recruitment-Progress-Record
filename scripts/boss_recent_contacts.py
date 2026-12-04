"""Read BOSS recent conversations via local ADB/UIAutomator. No third party modules.

python scripts/boss_recent_contacts.py --output data/boss-import/manual
The desktop app embeds this same script; status.json supports progress and cancel.
"""
import argparse
from contextlib import closing
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import uuid

PACKAGE = 'com.hpbr.bosszhipin'
CREATION_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0


def atomic_json(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, path)


def bounds(node):
    if node is None:
        return (0, 0, 0, 0)
    values = re.findall(r'\d+', node.get('bounds', ''))
    return tuple(map(int, values)) if len(values) == 4 else (0, 0, 0, 0)


def by_id(root, name):
    return next((n for n in root.iter('node') if n.get('resource-id', '').endswith('/' + name)), None)


def value(root, *names):
    for name in names:
        node = by_id(root, name)
        if node is not None and node.get('text'):
            return node.get('text').strip()
    return ''


def parse_contact_date(label, today):
    """Return a date, never treat salary or unknown labels as a date."""
    s = re.sub(r'\s+', ' ', label.strip()).replace('：', ':')
    if re.fullmatch(r'\d{1,2}:\d{2}', s):
        try:
            dt.datetime.strptime(s, '%H:%M')
            return today
        except ValueError:
            return None
    for word, days in [('前天', 2), ('昨天', 1), ('今天', 0), ('刚刚', 0)]:
        if s.startswith(word):
            return today - dt.timedelta(days=days)
    if re.fullmatch(r'\d+分钟前', s):
        return today
    weekday = re.fullmatch(r'(?:周|星期)([一二三四五六日天])(?: .*|\d.*)?', s)
    if weekday:
        target = '一二三四五六日'.index(weekday[1].replace('天', '日'))
        return today - dt.timedelta(days=(today.weekday() - target) % 7 or 7)
    match = re.match(r'^(?:(\d{4})[年/.-])?(\d{1,2})[月/.-](\d{1,2})(?:日)?(?:\s.*)?$', s)
    if match:
        try:
            year = int(match[1]) if match[1] else today.year
            result = dt.date(year, int(match[2]), int(match[3]))
            if not match[1] and result > today:
                result = result.replace(year=year - 1)
            return result
        except ValueError:
            return None
    return None


def contact_list(root):
    listing = by_id(root, 'recyclerView')
    if listing is None or by_id(root, 'contact_vp_root') is None:
        raise RuntimeError('请将 BOSS 停在「消息 → 聊天 → 全部」列表，再点击开始。')
    area = bounds(listing)
    rows = []
    for item in listing:
        name = value(item, 'tv_name')
        position = value(item, 'tv_position')
        stamp = value(item, 'tv_time_v2')
        # tv_time is salary in the observed BOSS version. Legacy layouts are
        # accepted only when their value actually parses as a timestamp.
        if not stamp:
            candidate = value(item, 'tv_time')
            if parse_contact_date(candidate, dt.date.today()) is not None:
                stamp = candidate
        if not name or not position or '发布了新职位' in name:
            continue
        box = bounds(item)
        # Partially clipped entries are picked up in the overlapping next page.
        name_node = by_id(item, 'tv_name')
        stamp_node = by_id(item, 'tv_time_v2')
        if bounds(name_node)[1] < area[1] or (stamp_node is not None and bounds(stamp_node)[3] > area[3]):
            continue
        if not stamp and box[3] >= area[3] - 4:
            continue
        parts = re.split(r'\s*[|｜]\s*', position, maxsplit=1)
        company, role = parts[0], parts[1] if len(parts) > 1 else ''
        preview = value(item, 'tv_msg')
        pinned = any('置顶' in (n.get('text','')+' '+n.get('content-desc','')) or
                     n.get('resource-id','').split('/')[-1] in ('iv_top','tv_top','iv_pinned','tv_pinned')
                     for n in item.iter('node'))
        rows.append(dict(hr=name, company=company, listRole=role, timeLabel=stamp,
                         salary=value(item, 'tv_time'), preview=preview, pinned=pinned,
                         x=(area[0] + area[2]) // 2,
                         y=(max(box[1], area[1]) + min(box[3], area[3])) // 2))
    return rows, area


def row_key(row):
    return (row['hr'], row['company'], row['listRole'], row['timeLabel'], row['preview'])


def contact_key(row):
    return tuple(row['sourceIdentity']) if row.get('sourceIdentity') else (row['hr'], row['company'], row.get('listRole',''))


def page_keys(rows):
    return {contact_key(row) for row in rows}


def save_to_knowledge(folder, database, document_id, final_status=None):
    """Commit a finished scan without requiring the desktop window to poll."""
    state = dict(final_status) if final_status else json.loads((folder / 'status.json').read_text(encoding='utf-8'))
    if state['state'] == 'running':
        raise RuntimeError('扫描仍在运行，尚不能保存最终文档。')
    result = json.loads((folder / 'result.json').read_text(encoding='utf-8'))
    if not result['rows'] and not result.get('pending'):
        return None
    title = result['title'] + ('' if state['state'] == 'completed' else '（部分结果）')
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    with closing(sqlite3.connect(database, timeout=30)) as connection:
        with connection:
            connection.execute('INSERT OR IGNORE INTO knowledge_documents(id,category,title,content,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                               (document_id, result['category'], title, result['content'], now, now))
    state['documentId'] = document_id
    atomic_json(folder / 'status.json', state)
    return document_id


def find_adb(explicit=None):
    if explicit:
        if Path(explicit).is_file():
            return str(Path(explicit).resolve())
        raise RuntimeError('指定的 ADB 路径不存在。')
    configured = os.environ.get('ADB_PATH')
    if configured:
        return find_adb(configured)
    found = shutil.which('adb')
    if found:
        return found
    roots = list(Path.cwd().parents)[:4] + [Path.cwd(), Path(__file__).resolve().parent]
    for root in roots:
        for suffix in ('.tools/platform-tools/adb.exe', '.tools/.android-sdk/platform-tools/adb.exe',
                       'platform-tools/adb.exe', 'code_LINK/.tools/platform-tools/adb.exe',
                       'NagaAgent_Android/.tools/.android-sdk/platform-tools/adb.exe'):
            candidate = root / suffix
            if candidate.is_file():
                return str(candidate)
    for variable in ('ANDROID_HOME', 'ANDROID_SDK_ROOT', 'LOCALAPPDATA'):
        root = os.environ.get(variable)
        if root:
            for suffix in ('platform-tools/adb.exe', 'Android/Sdk/platform-tools/adb.exe'):
                candidate = Path(root) / suffix
                if candidate.is_file():
                    return str(candidate)
    raise RuntimeError('未找到 ADB。请安装 Android SDK Platform Tools，将 adb 加入 PATH，或设置 ADB_PATH。')


class Cancelled(Exception):
    pass


class Scanner:
    def __init__(self, args):
        self.args = args
        self.folder = Path(args.output).resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.rows = []
        self.notes = []
        self.seen = set()
        self.pages = 0
        self.today = dt.date.today()
        self.cutoff = self.today - dt.timedelta(days=2)
        self.serial = None
        self.adb_path = None
        self.state = 'running'
        self.message = '正在检查 ADB 和手机连接…'
        self.phase = 'checking'
        self.manifest = []
        self.coverage = {'complete': False, 'reason': '', 'boundaryPages': [], 'unknownDates': []}
        self.audit_index = 0
        self.document_id = getattr(args, 'document_id', None) or f'boss-{uuid.uuid4()}'
        self.started_at = dt.datetime.now(dt.timezone.utc).isoformat()
        self.checkpoint_writable = not getattr(args,'resume',False)

    def check_cancel(self):
        if (self.folder / 'cancel').exists():
            raise Cancelled()

    def progress(self, message=None):
        if message:
            self.message = message
            if getattr(self, '_last_printed', None) != message:
                print(message, flush=True)
                self._last_printed = message
        atomic_json(self.folder / 'status.json', self.status_data())

    def status_data(self):
        date_counts = {str(self.cutoff+dt.timedelta(days=n)):0 for n in range(3)}
        for row in self.manifest:
            date_counts[row['contactDate']] = date_counts.get(row['contactDate'],0)+1
        return dict(state=self.state, message=self.message,
            count=len(self.rows), pages=self.pages, serial=self.serial, startDate=str(self.cutoff),
            endDate=str(self.today), notes=self.notes, outputDir=str(self.folder), phase=self.phase,
            discovered=len(self.manifest), pending=max(0,len(self.manifest)-len(self.rows)),
            coverage=self.coverage, updatedAt=dt.datetime.now(dt.timezone.utc).isoformat(),
            pid=os.getpid(), version=2, dateCounts=date_counts)

    def run_command(self, args, timeout=25, check_cancel=True):
        if check_cancel:
            self.check_cancel()
        result = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=CREATION_FLAGS)
        out = result.stdout.decode('utf-8', errors='replace')
        if result.returncode:
            raise RuntimeError(result.stderr.decode('utf-8', errors='replace').strip() or out.strip() or 'ADB 执行失败')
        return out

    def adb(self, *args, check_cancel=True):
        return self.run_command([self.adb_path, '-s', self.serial, *map(str, args)], check_cancel=check_cancel)

    def snapshot(self, check_cancel=True):
        last_error = None
        for _ in range(3):
            try:
                dump = self.adb('shell', 'uiautomator', 'dump', '/sdcard/campus-boss-ui.xml', check_cancel=check_cancel)
                if 'dumped to:' not in dump:
                    raise ValueError('UIAutomator 未确认生成本次界面，拒绝读取旧快照。')
                xml = self.adb('shell', 'cat', '/sdcard/campus-boss-ui.xml', check_cancel=check_cancel)
                root = ET.fromstring(xml[xml.index('<?xml'):])
                if not any(n.get('package') == PACKAGE for n in root.iter('node')):
                    raise RuntimeError('手机已离开 BOSS 或处于锁屏；已暂停读取，请回到消息列表重新开始。')
                return root
            except (ET.ParseError, ValueError, subprocess.TimeoutExpired) as error:
                last_error = error
                time.sleep(.4)
        raise RuntimeError(f'手机界面读取失败，请保持解锁后重试。{last_error}')

    def swipe(self, area, down=False, fraction=.35):
        x1, y1, x2, y2 = area
        x = (x1 + x2) // 2
        top, bottom = int(y1 + (y2-y1)*(.5-fraction/2)), int(y1 + (y2-y1)*(.5+fraction/2))
        self.adb('shell', 'input', 'swipe', x, top if down else bottom, x, bottom if down else top, 850)
        time.sleep(.3)

    def audit_page(self, root, rows, phase):
        """Keep replayable evidence of the dates and scroll continuity."""
        self.audit_index += 1
        directory = self.folder / 'pages'
        directory.mkdir(exist_ok=True)
        stem = f'{self.audit_index:04d}-{phase}'
        (directory / f'{stem}.xml').write_bytes(ET.tostring(root, encoding='utf-8', xml_declaration=True))
        entry = dict(index=self.audit_index, phase=phase,
                     contacts=[{k:v for k,v in row.items() if k not in ('x','y')} for row in rows])
        with (self.folder / 'pages.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(entry, ensure_ascii=False)+'\n')
        # Screenshots are local evidence for checking human-visible dates.
        if getattr(self.args, 'screenshots', False):
            raw = subprocess.run([self.adb_path,'-s',self.serial,'exec-out','screencap','-p'],
                                 capture_output=True, timeout=25, creationflags=CREATION_FLAGS)
            if raw.returncode == 0 and raw.stdout.startswith(b'\x89PNG'):
                (directory / f'{stem}.png').write_bytes(raw.stdout)

    def advance_list(self, rows, area, down=False):
        """A page may be accepted only when it overlaps the previous page."""
        previous = page_keys(rows)
        self.swipe(area, down=down)
        root = self.snapshot()
        following, next_area = contact_list(root)
        if not previous or previous & page_keys(following):
            return root, following, next_area
        self.progress('翻页未重叠，正在自动回退以补齐联系人…')
        # Back up in small steps until the previous page is visible again.
        # Unconfirmed gap pages never establish a date boundary.
        for _ in range(12):
            self.swipe(next_area, down=not down, fraction=.12)
            root = self.snapshot()
            following, next_area = contact_list(root)
            if previous & page_keys(following):
                return root, following, next_area
        raise RuntimeError('翻页出现无法恢复的缺口，无法确认近三天覆盖完整，已保留清单和页面证据。')

    def rewind_list(self):
        self.progress('正在自动回到聊天列表顶部…')
        root = self.snapshot()
        rows, area = contact_list(root)
        stable = 0
        for _ in range(160):
            self.progress('正在自动回到聊天列表顶部…')
            previous = page_keys(rows)
            root, following, area = self.advance_list(rows, area, down=True)
            # Include text and geometry to avoid treating overlap as an edge.
            signature = ET.tostring(root)
            if page_keys(following) == previous and signature == getattr(self, '_rewind_xml', None):
                stable += 1
                if stable >= 2:
                    return root, following, area
            else:
                stable = 0
            self._rewind_xml = signature
            rows = following
        raise RuntimeError('未能确认列表顶部，已停止以避免漏读。')

    def tap_node(self, node):
        x1,y1,x2,y2 = bounds(node)
        if x2 <= x1 or y2 <= y1:
            raise RuntimeError('职位卡片位置不可用。')
        self.adb('shell', 'input', 'tap', (x1+x2)//2, (y1+y2)//2)
        time.sleep(.4)

    def return_list(self):
        # Limit recovery; never press Back after recognising the list.
        for _ in range(3):
            root = self.snapshot(check_cancel=False)
            if by_id(root, 'contact_vp_root') is not None:
                return root
            self.adb('shell', 'input', 'keyevent', 4, check_cancel=False)
            time.sleep(.3)
        raise RuntimeError('未能返回聊天列表，已保留结果。请手动回到消息列表后重试。')

    def read_chat(self, row):
        result = {k:v for k,v in row.items() if k not in ('x','y')}
        result['sourceIdentity'] = list(contact_key(row))
        result.update(job='', location='', requirements='', jd='', verification='')
        self.adb('shell', 'input', 'tap', row['x'], row['y'])
        time.sleep(.4)
        try:
            previous = None
            root = self.snapshot()
            if by_id(root, 'editText_with_scrollbar') is None:
                raise RuntimeError('进入的页面不是聊天页，未继续操作。')
            actual_hr = value(root, 'tv_title')
            if actual_hr and actual_hr != row['hr']:
                raise RuntimeError(f'联系人发生变化，期望 {row["hr"]}，实际 {actual_hr}，请重试。')
            for turn in range(25):
                self.check_cancel()
                card_title = by_id(root, 'tv_position_name')
                if card_title is not None and card_title.get('text'):
                    break
                signature = [(n.get('resource-id'), n.get('text'), n.get('bounds')) for n in root.iter('node') if n.get('text')]
                if signature == previous:
                    # A second identical read guards against loading delays.
                    time.sleep(.5)
                    retry = self.snapshot()
                    retry_signature = [(n.get('resource-id'), n.get('text'), n.get('bounds')) for n in retry.iter('node') if n.get('text')]
                    root = retry
                    if value(retry, 'tv_position_name') or retry_signature == signature:
                        break
                    continue
                previous = signature
                area_node = by_id(root, 'mRecycleView')
                if area_node is None:
                    area_node = by_id(root, 'mListParentView')
                if area_node is None:
                    raise RuntimeError('未找到聊天滚动区域。')
                self.progress(f'正在读取 {row["hr"]} · {row["company"]}，聊天向上翻第 {turn+1} 页…')
                self.swipe(bounds(area_node), down=True)
                root = self.snapshot()
            title = value(root, 'tv_position_name')
            if not title:
                result['job'] = row['listRole'] or '待核对'
                result['verification'] = '未找到顶部职位卡片，岗位为列表简称，需核对'
                return result
            result['job'] = title
            result['company'] = value(root, 'tv_company_name') or row['company']
            result['salary'] = value(root, 'tv_salary') or row['salary']
            request = by_id(root, 'll_request')
            if request is not None:
                texts = [n.get('text') for n in request.iter('node') if n.get('text')]
                result['location'] = texts[0] if texts else ''
                result['requirements'] = ' / '.join(texts[1:])
            # The title area is the read-only navigation target. Never tap the
            # card footer (favourite), chat input, send CV or greeting controls.
            self.tap_node(by_id(root, 'tv_position_name'))
            detail = self.snapshot()
            result['jd'] = value(detail, 'tv_description')
            if not result['jd']:
                result['verification'] = '已核对聊天顶部职位卡片；职位详情未读取'
            else:
                result['verification'] = '已核对顶部职位卡片及职位详情'
            return result
        finally:
            self.return_list()

    def scan(self):
        self.progress()
        self.adb_path = find_adb(self.args.adb)
        devices_output = self.run_command([self.adb_path, 'devices', '-l'])
        devices = [line.split()[0] for line in devices_output.splitlines() if re.search(r'^\S+\s+device(?:\s|$)', line)]
        if self.args.serial:
            if self.args.serial not in devices:
                raise RuntimeError('指定手机未连接或未授权 USB 调试。请在手机上允许此电脑调试。')
            self.serial = self.args.serial
        elif len(devices) == 1:
            self.serial = devices[0]
        elif not devices:
            raise RuntimeError('没有可读取的手机。请接入 USB、开启 USB 调试，并在手机上允许此电脑调试。')
        else:
            raise RuntimeError('检测到多台手机。请只保留目标手机连接，或用脚本 --serial 指定设备。')
        # Device-local date is authoritative for the right-hand list timestamps.
        self.today = dt.date.fromisoformat(self.adb('shell', 'date', '+%Y-%m-%d').strip())
        self.cutoff = self.today - dt.timedelta(days=2)
        if getattr(self.args, 'resume', False) and (self.folder / 'result.json').exists():
            previous_result = json.loads((self.folder / 'result.json').read_text(encoding='utf-8'))
            if previous_result.get('version') != 2 or previous_result.get('serial') != self.serial or previous_result.get('endDate') != str(self.today):
                raise RuntimeError('恢复记录的版本、手机或日期已变化，请开始新的扫描。')
            self.rows = previous_result['rows']
        self.checkpoint_writable = True
        self.collect_manifest()
        if getattr(self.args, 'list_only', False):
            self.notes.append('仅收集消息列表，未核对岗位卡片。')
            self.rows = [self.fallback_row(row, '仅列表模式，岗位待核对') for row in self.manifest]
            self.phase = 'saving'
            return '列表连续性与日期边界已确认（仅列表模式）'
        self.enrich_manifest()
        if dt.date.fromisoformat(self.adb('shell','date','+%Y-%m-%d').strip()) != self.today:
            raise RuntimeError('扫描期间手机已跨到下一天，请新建扫描以重新确认三天范围。')
        self.phase = 'saving'
        return '列表连续性、日期边界和岗位清单处理均已确认'

    def save_manifest(self):
        atomic_json(self.folder / 'manifest.json', dict(version=2, serial=self.serial,
            startDate=str(self.cutoff), endDate=str(self.today), contacts=self.manifest, coverage=self.coverage))

    def collect_manifest(self):
        self.phase = 'listing'
        root, rows, area = self.rewind_list()
        collected, unknown = {}, {}
        previous_xml, stable = None, 0
        for page in range(getattr(self.args, 'max_pages', 200)):
            self.check_cancel()
            self.pages = page + 1
            self.audit_page(root, rows, 'listing')
            boundary = None
            for row in rows:
                identity = contact_key(row)
                day = parse_contact_date(row['timeLabel'], self.today)
                if day is None or day > self.today:
                    unknown[identity] = dict(row)
                    continue
                unknown.pop(identity, None)
                if day < self.cutoff:
                    if not row.get('pinned') and boundary is None:
                        boundary = dict(page=page+1, hr=row['hr'], company=row['company'],
                                        label=row['timeLabel'], date=str(day))
                    continue
                if boundary and not row.get('pinned'):
                    raise RuntimeError('同一页联系人日期顺序矛盾，可能存在未识别的置顶或列表变动；已停止下滑，请检查页面记录。')
                entry = {k:v for k,v in row.items() if k not in ('x','y')}
                entry['contactDate'] = str(day)
                collected[identity] = entry
            self.manifest = list(collected.values())
            self.coverage['unknownDates'] = [dict(hr=r['hr'],company=r['company'],timeLabel=r['timeLabel']) for r in unknown.values()]
            self.save_manifest()
            self.progress(f'第 {page+1} 页消息列表，已发现 {len(self.manifest)} 位近三天联系人；正在连续遍历…')
            if boundary is not None:
                self.coverage.update(complete=not unknown, reason='发现首条早于日期范围的非置顶联系人，停止下滑', boundary=boundary)
                self.coverage['boundaryPages'] = [boundary]
                break
            signature = ET.tostring(root)
            stable = stable+1 if signature == previous_xml else 0
            if stable >= 2:
                self.coverage.update(complete=not unknown, reason='已确认列表底部')
                break
            previous_xml = signature
            if not rows:
                raise RuntimeError('列表没有可识别的联系人，无法确认覆盖范围。')
            root, rows, area = self.advance_list(rows, area)
        else:
            raise RuntimeError('达到列表翻页上限，覆盖未确认，可继续扫描。')
        self.save_manifest()
        if unknown:
            self.notes = [f'日期无法识别：{r["hr"]} · {r["company"]}（{r["timeLabel"]}）' for r in unknown.values()]
            raise RuntimeError('列表存在无法判断日期的联系人，覆盖尚未确认，请检查 manifest.json 和 pages 记录。')

    @staticmethod
    def fallback_row(row, reason):
        result = {k:v for k,v in row.items() if k not in ('x','y')}
        result['sourceIdentity'] = list(contact_key(row))
        result.update(job=row['listRole'] or '待核对', location='', requirements='', jd='', verification=reason)
        return result

    def enrich_manifest(self):
        self.phase = 'details'
        targets = {contact_key(r):r for r in self.manifest}
        verified = {contact_key(r):r for r in self.rows if r.get('job') and '待核对' not in r.get('verification','') and '需核对' not in r.get('verification','')}
        self.rows = [dict(verified[k], contactDate=r['contactDate'], timeLabel=r['timeLabel']) for k,r in targets.items() if k in verified]
        processed = {contact_key(r) for r in self.rows}
        if len(processed) == len(targets):
            return
        root, rows, area = self.rewind_list()
        stable, previous = 0, None
        for page in range(getattr(self.args, 'max_pages', 200)):
            self.check_cancel()
            self.audit_page(root, rows, 'details')
            for row in list(rows):
                identity = contact_key(row)
                if identity not in targets or identity in processed:
                    continue
                fresh, _ = contact_list(self.snapshot())
                current = next((r for r in fresh if contact_key(r)==identity), None)
                if current is None:
                    break
                current['contactDate'] = targets[identity]['contactDate']
                self.progress(f'正在核对岗位 {len(processed)+1}/{len(targets)}：{row["hr"]} · {row["company"]}')
                try:
                    result = self.read_chat(current)
                except Cancelled:
                    raise
                except Exception as error:
                    self.return_list()
                    result = self.fallback_row(current, f'岗位待核对：{error}')
                self.rows.append(result)
                processed.add(identity)
                self.write_documents()
                self.progress()
            if len(processed) == len(targets):
                failures = [r for r in self.rows if '待核对' in r.get('verification','') or '需核对' in r.get('verification','')]
                if failures:
                    raise RuntimeError(f'{len(failures)} 个岗位卡片未核对成功，请用继续扫描重试；联系人清单已完整保存。')
                return
            root = self.snapshot()
            fresh, area = contact_list(root)
            if any(contact_key(r) in targets and contact_key(r) not in processed for r in fresh):
                rows = fresh
                continue
            signature = (ET.tostring(root), len(processed))
            stable = stable+1 if signature == previous else 0
            previous = signature
            if stable >= 2:
                break
            boundary_visible = any(not r.get('pinned') and (parse_contact_date(r['timeLabel'],self.today) or self.today) < self.cutoff for r in fresh)
            if boundary_visible:
                break
            root, rows, area = self.advance_list(fresh, area)
        missing = [r for k,r in targets.items() if k not in processed]
        self.notes.extend(f'尚未读取岗位：{r["hr"]} · {r["company"]}' for r in missing)
        raise RuntimeError(f'还有 {len(missing)} 个清单联系人未找到，结果不完整，可继续扫描。')

    def write_documents(self):
        def sort_key(row):
            stamp = re.search(r'(\d{1,2})[:：](\d{2})', row['timeLabel'])
            return (row['contactDate'], int(stamp[1])*60 + int(stamp[2]) if stamp else 0)
        self.rows.sort(key=sort_key, reverse=True)
        output_rows = list(self.rows)
        done = {contact_key(row) for row in self.rows}
        output_rows.extend(self.fallback_row(r, '尚未读取岗位，等待继续扫描') for r in self.manifest if contact_key(r) not in done)
        output_rows.sort(key=sort_key, reverse=True)
        title = f'BOSS 近三天沟通岗位（{self.cutoff} 至 {self.today}）'
        paragraph = lambda text: dict(type='paragraph', content=[dict(type='text', text=str(text))]) if text else dict(type='paragraph')
        def cell(text, header=False):
            return dict(type='tableHeader' if header else 'tableCell', content=[paragraph(text)])
        headers = ['最近沟通', '公司名称', '岗位名称', 'HR', '薪资', '地点 / 要求', '核对情况']
        data = [[f'{r["contactDate"]} {r["timeLabel"]}', r['company'], r['job'], r['hr'], r['salary'],
                 ' / '.join(filter(None, [r['location'], r['requirements']])), r['verification']] for r in output_rows]
        content = [dict(type='heading', attrs=dict(level=1), content=[dict(type='text', text=title)]),
            paragraph(f'按手机日期筛选今天、昨天、前天，清单 {len(output_rows)} 条，已处理岗位 {len(self.rows)} 条。消息列表右侧 HH:mm 代表今天。时间为列表最新消息时间，包含双方沟通。'),
            paragraph(f'扫描状态：{self.message}。来源为已连接手机的 BOSS 消息列表及聊天顶部职位卡片。'),
            dict(type='table', content=[dict(type='tableRow', content=[cell(t, True) for t in headers])] +
                 [dict(type='tableRow', content=[cell(t) for t in row]) for row in data])]
        markdown = ['# ' + title, '', f'共 {len(self.rows)} 条，按消息列表最新沟通时间筛选今天、昨天、前天。', '', '扫描状态：' + self.message, '',
                    '| ' + ' | '.join(headers) + ' |', '| ' + ' | '.join(['---']*len(headers)) + ' |']
        for row in data:
            markdown.append('| ' + ' | '.join(str(t).replace('|', '\\|').replace('\n', '<br>') for t in row) + ' |')
        for i, row in enumerate(output_rows, 1):
            heading = f'{i}. {row["company"]} · {row["job"]}'
            content.append(dict(type='heading', attrs=dict(level=2), content=[dict(type='text', text=heading)]))
            content.append(paragraph('最近消息摘要：' + row['preview']))
            markdown.extend(['', '## ' + heading, '', '最近消息摘要：' + row['preview'], ''])
            if row['jd']:
                content.extend(paragraph(line) for line in row['jd'].splitlines())
                markdown.append(row['jd'])
        if self.notes:
            content.append(paragraph('待核对事项：' + '；'.join(self.notes)))
            markdown.extend(['', '## 待核对事项', '', *self.notes])
        atomic_json(self.folder / 'result.json', dict(version=2, serial=self.serial, startDate=str(self.cutoff),endDate=str(self.today),
            coverage=self.coverage, title=title, category='求职记录/BOSS沟通', rows=self.rows, pending=[r for r in self.manifest if contact_key(r) not in done],
            content=json.dumps(dict(format='campus-knowledge-v1', doc=dict(type='doc', content=content)), ensure_ascii=False)))
        (self.folder / '沟通岗位汇总.md').write_text('\n'.join(markdown) + '\n', encoding='utf-8')

    def run(self):
        device_lock = None
        try:
            # Hold an OS lock across CLI and desktop runs, including across app
            # restarts. Two scripts must never operate the same phone at once.
            device_lock = open(Path(tempfile.gettempdir()) / 'campus-boss-scanner.lock', 'a+b')
            device_lock.seek(0)
            if os.name == 'nt':
                import msvcrt
                if device_lock.read(1) == b'':
                    device_lock.write(b'0')
                    device_lock.flush()
                device_lock.seek(0)
                try:
                    msvcrt.locking(device_lock.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    raise RuntimeError('另一个 BOSS 脚本正在操作手机，请等待其完成或停止后重试。')
            else:
                import fcntl
                fcntl.flock(device_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if getattr(self.args, 'resume', False):
                (self.folder / 'cancel').unlink(missing_ok=True)
            reason = self.scan()
            if not self.coverage['complete']:
                raise RuntimeError('列表覆盖范围尚未确认，不能标记完整完成。')
            self.state, self.message = ('listed' if getattr(self.args, 'list_only',False) else 'completed'), f'扫描完成：{reason}，清单 {len(self.manifest)} 条，已处理 {len(self.rows)} 条'
        except Cancelled:
            self.state, self.message = 'cancelled', f'已停止，保留已读取的 {len(self.rows)} 条；本次结果不完整'
        except KeyboardInterrupt:
            self.state, self.message = 'cancelled', '已通过 Ctrl+C 停止，已保存清单和处理进度。'
        except Exception as error:
            self.state, self.message = 'error', f'{error} 已读取 {len(self.rows)} 条，结果可能不完整。'
        finally:
            if self.checkpoint_writable:
                self.write_documents()
            if getattr(self.args, 'database', None):
                try:
                    final_status = self.status_data()
                    final_state = self.state
                    self.state = 'running'
                    self.phase = 'saving'
                    self.progress('正在将文档保存到知识积累…')
                    self.state = final_state
                    self.message = final_status['message']
                    document_id = save_to_knowledge(self.folder, self.args.database, self.document_id, final_status) if self.checkpoint_writable else None
                    if not document_id:
                        self.progress()
                except Exception as error:
                    self.notes.append(f'文档入库失败，原始结果仍在输出目录：{error}')
                    self.state = 'error'
                    self.message = '文档尚未成功入库，可继续扫描或检查数据库路径。'
                    self.progress()
            else:
                self.progress()
            if device_lock is not None:
                device_lock.close()
        return 1 if self.state == 'error' else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', help='每次新扫描使用独立目录；省略时自动创建')
    parser.add_argument('--adb')
    parser.add_argument('--serial')
    parser.add_argument('--max-pages', type=int, default=200)
    parser.add_argument('--list-only', action='store_true', help='仅验证列表覆盖范围，输出状态 listed，不视为完成岗位读取')
    parser.add_argument('--screenshots', action='store_true', help='为列表页保存本机截图以供排查')
    parser.add_argument('--resume', action='store_true', help='保留输出目录中已核对的条目，重新遍历列表补齐')
    parser.add_argument('--database', help='完成后自动写入现有的 career.sqlite 知识文档表')
    parser.add_argument('--document-id')
    parser.add_argument('--watch-result', action='store_true', help='仅等待指定目录扫描完成并入库，不操作手机')
    args = parser.parse_args()
    if args.resume and not args.output:
        parser.error('--resume 需要原扫描的 --output 目录')
    if not args.output:
        args.output = str(Path(__file__).resolve().parent.parent/'data'/'boss-import'/str(uuid.uuid4()))
    if args.max_pages < 3:
        parser.error('--max-pages 至少为 3')
    if not args.resume and not args.watch_result and (Path(args.output)/'result.json').exists():
        parser.error('输出目录已有扫描结果，请用 --resume 继续，或使用新的输出目录。')
    if args.watch_result:
        if not args.database:
            parser.error('--watch-result 需要 --database')
        folder = Path(args.output).resolve()
        while True:
            state = json.loads((folder / 'status.json').read_text(encoding='utf-8'))
            if state['state'] != 'running':
                break
            time.sleep(1)
        save_to_knowledge(folder, args.database, args.document_id or f'boss-{uuid.uuid4()}')
        return 0
    return Scanner(args).run()


if __name__ == '__main__':
    sys.exit(main())
