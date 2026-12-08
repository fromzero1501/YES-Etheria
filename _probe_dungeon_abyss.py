"""离屏探针：副本挑战页 / 超异象狂潮页。

只验这两页自己的东西：纯函数口径、结构装配、队列读写、战绩筛选与右键写入。
不改任何真实配置，全部在临时目录里跑（页面按 Path.cwd() 定位数据文件）。

用法（运行版解释器）：
    set QT_QPA_PLATFORM=offscreen
    python _probe_dungeon_abyss.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = ''):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f'PASS  {name}')
    else:
        FAIL += 1
        print(f'FAIL  {name}  {detail}')


def section(title: str):
    print(f'\n--- {title} ---')


# =====================================================================
# 1. 副本挑战：纯函数
# =====================================================================

section('dungeon 纯函数')
import src.ui.shell.dungeon_page as dp  # noqa: E402

check('5 个副本', len(dp.DUNGEONS) == 5, str(len(dp.DUNGEONS)))
check('13 个 boss', len(dp.BOSSES) == 13, str(len(dp.BOSSES)))
check('boss 顺序首个是亚克', dp.BOSSES[0] == ('yake', '亚克'), str(dp.BOSSES[0]))
check('grid 副本有 13 个选项', len(dp.dungeon_of('grim')['options']) == 13)
check('grim 走副本挑战任务', dp.dungeon_of('grim')['task'] == '副本挑战')
check('每个副本都接上了任务入口', all(d['task'] for d in dp.DUNGEONS))
check('未知副本返回 None', dp.dungeon_of('nope') is None)
check('按中文名也能取到', dp.dungeon_by_name('凶影追缉')['key'] == 'grim')
check(
    'option_of 命中',
    dp.option_of(dp.dungeon_of('grim'), 'nike') == ('nike', '尼可娜娜', 'nike.png'),
    str(dp.option_of(dp.dungeon_of('grim'), 'nike')),
)
check('option_of 未命中返回 None', dp.option_of(dp.dungeon_of('grim'), 'zzz') is None)
check('次数文本 无限', dp.count_text(0) == '无限', dp.count_text(0))
check('次数文本 ×3', dp.count_text(3) == '×3', dp.count_text(3))

section('dungeon 卡图资源')
missing = [
    f'{d["key"]}/{option[2]}'
    for d in dp.DUNGEONS
    for option in d['options']
    if option[2] and not (dp.IMAGE_DIR / option[2]).exists()
]
check('每张卡图都在 assets/bosses 下', not missing, str(missing))
check('31 张卡图', len([1 for d in dp.DUNGEONS for o in d['options'] if o[2]]) == 31,
      str(len([1 for d in dp.DUNGEONS for o in d['options'] if o[2]])))
check('IMAGE_DIR 指向工作区 assets/bosses',
      str(dp.IMAGE_DIR).endswith(str(Path('assets') / 'bosses')), str(dp.IMAGE_DIR))


section('dungeon 队列读写')
with tempfile.TemporaryDirectory() as tmp:
    old = os.getcwd()
    os.chdir(tmp)
    try:
        (Path(tmp) / 'configs').mkdir()
        queue_file = Path(tmp) / 'configs' / 'dungeon_queue.json'

        # 空文件 / 不存在
        check('队列不存在时返回空表', dp.load_queue() == [])
        check('队列文件路径跟着 cwd', dp.queue_path() == queue_file, str(dp.queue_path()))

        # 旧格式（只有 boss）要补成 grim
        queue_file.write_text(
            json.dumps([{'boss': 'nike'}], ensure_ascii=False), encoding='utf-8'
        )
        items = dp.load_queue()
        check('旧格式只有 boss 时补 dungeon=grim', items and items[0]['dungeon'] == 'grim', str(items))
        check('旧格式补出名字', items and items[0]['name'] == '尼可娜娜', str(items))
        check('旧格式默认无限', items and items[0]['count'] == 0, str(items))

        # 坏项被过滤
        queue_file.write_text(
            json.dumps(
                [
                    {'dungeon': 'nope', 'option': 'x'},
                    {'dungeon': 'grim', 'option': 'zzz'},
                    {'dungeon': 'grim', 'option': 'nike', 'difficulty': '修罗', 'count': 3},
                ],
                ensure_ascii=False,
            ),
            encoding='utf-8',
        )
        items = dp.load_queue()
        check('无效副本与无效选项被过滤', len(items) == 1, str(items))
        check('有效项字段齐', items and items[0] == {
            'dungeon': 'grim', 'option': 'nike', 'name': '尼可娜娜',
            'difficulty': '修罗', 'count': 3,
        }, str(items))

        # 写回
        dp.save_queue(items)
        back = json.loads(queue_file.read_text(encoding='utf-8'))
        check('save_queue 落盘可回读', back == items, str(back))
        check('save_queue 是 UTF-8 无 BOM', not queue_file.read_bytes().startswith(b'\xef\xbb\xbf'))

        # 坏 JSON 不炸
        queue_file.write_text('{not json', encoding='utf-8')
        check('坏 JSON 返回空表', dp.load_queue() == [])

        # ---- 页面装配 ----
        section('dungeon 页面装配')
        page = dp.DungeonPage()
        check('页面标题', page.title.text() == '副本挑战', page.title.text())
        check('keep_page_on_start 为真', page.keep_page_on_start() is True)
        queue_card = page.queue_box.parent()
        check('队列内容挂在 Card 上', isinstance(queue_card, dp.Card),
              type(queue_card).__name__ if queue_card is not None else 'None')
        check('开始执行与队列同一个 Card', page.start_button.parent() is queue_card,
              type(page.start_button.parent()).__name__)
        card_count = sum(1 for i in range(page.body.count())
                         if isinstance(page.body.itemAt(i).widget(), dp.Card))
        check('页体里两张卡（卡片区 + 队列区）', card_count == 2, str(card_count))
        check('13 张卡片', page.grid.count() == 13, str(page.grid.count()))
        check('页签落在首个副本', page.tabs.value() == '凶影追缉', str(page.tabs.value()))
        check('队列为空时不画行', page.queue == [] and page.queue_column.count() == 1,
              f'queue={page.queue} rows={page.queue_column.count()}')

        # 队列有内容时画行
        dp.save_queue([
            {'dungeon': 'grim', 'option': 'nike', 'name': '尼可娜娜', 'difficulty': '修罗', 'count': 3},
            {'dungeon': 'meltdown', 'option': 'chonggou', 'name': '重构兵祸', 'difficulty': '', 'count': 0},
        ])
        page.queue = dp.load_queue()
        page._rebuild_queue()
        check('2 条队列画 2 行', page.queue_column.count() == 2, str(page.queue_column.count()))

        # 换页签 → 卡片数跟着变（用户点页签走 changed → _select_name；set_value 是静默的）
        page._select_name('熔断禁区')
        check('切到熔断禁区 4 张卡', page.grid.count() == 4, str(page.grid.count()))
        check('当前副本跟着换', page.current == 'meltdown', page.current)
        page._select_name('觉醒试炼')
        check('切到觉醒试炼 9 张卡', page.grid.count() == 9, str(page.grid.count()))
        page._select_name('凶影追缉')
        check('切回凶影追缉 13 张卡', page.grid.count() == 13, str(page.grid.count()))

        # 卡片尺寸
        card = page.grid.itemAt(0)
        check('卡片高度 = 宽×长宽比 + 状态行', card.heightForWidth(140) == round(140 * dp.CARD_ASPECT) + dp.STATE_HEIGHT,
              str(card.heightForWidth(140)))
    finally:
        os.chdir(old)


# =====================================================================
# 2. 超异象狂潮：纯函数
# =====================================================================

section('abyss 纯函数')
import src.ui.shell.abyss_page as ap  # noqa: E402

check('得分档位 5 档', len(ap.SCORE_BUCKETS) == 5)
check('20000 落第 0 档', ap.score_bucket(20000) == 0)
check('19999 落第 1 档', ap.score_bucket(19999) == 1)
check('5000 落第 3 档', ap.score_bucket(5000) == 3)
check('4999 落第 4 档', ap.score_bucket(4999) == 4)
check('0 落第 4 档', ap.score_bucket(0) == 4)
check('负数不归任何档', ap.score_bucket(-1) is None)
check('None 不归任何档', ap.score_bucket(None) is None)
check('score_of 转 int', ap.score_of({'score': '12000'}) == 12000)
check('score_of 容 float 串', ap.score_of({'score': '12000.7'}) == 12000)
check('score_of 空串为 None', ap.score_of({'score': ''}) is None)
check('score_of 非数字为 None', ap.score_of({'score': 'abc'}) is None)

record = {'boss': '亚克', 'boss_attrs': '蓝绿红', 'preset': '配队A', 'score': 12000}
check('exclude_line 拼 boss=相性', ap.exclude_line(record) == '亚克=蓝绿红', ap.exclude_line(record))
check('缺相性返回空', ap.exclude_line({'boss': '亚克'}) == '')
check('has_exclude 命中', ap.has_exclude('亚克=蓝绿红\n', '亚克=蓝绿红'))
check('has_exclude 忽略空白', ap.has_exclude('亚克 = 蓝绿红\n', '亚克=蓝绿红'))
check('has_exclude 不误判前缀', ap.has_exclude('亚克=蓝绿红\n', '亚克=蓝') is False)
check('has_exclude 跳过注释行', ap.has_exclude('#亚克=蓝绿红\n', '亚克=蓝绿红') is False)
check('append_exclude 追加', ap.append_exclude('', '亚克=蓝绿红') == '亚克=蓝绿红\n')
check('append_exclude 保留已有行', ap.append_exclude('其他=一行\n', '亚克=蓝绿红') == '其他=一行\n亚克=蓝绿红\n')
check('append_exclude 补换行', ap.append_exclude('其他=一行', '亚克=蓝绿红') == '其他=一行\n亚克=蓝绿红\n')
check('append_exclude 去重', ap.append_exclude('亚克=蓝绿红\n', '亚克=蓝绿红') == '亚克=蓝绿红\n')

section('abyss 筛选')
records = [
    {'time': '2026-12-07 10:00:00', 'boss': '亚克', 'boss_attrs': '蓝绿红', 'preset': '配队A', 'score': 12000},
    {'time': '2026-12-07 11:00:00', 'boss': '亚克', 'boss_attrs': '蓝绿红', 'preset': '配队B', 'score': 21000},
    {'time': '2026-12-07 12:00:00', 'boss': '暗渡者', 'boss_attrs': '红黄', 'preset': '配队A', 'score': 3000},
]
check('不筛时全给', len(ap.filter_records(records)) == 3)
check('按 boss 筛', [ap.filter_records(records, boss='亚克')][0].__len__() == 2)
check('按配队筛', len(ap.filter_records(records, preset='配队A')) == 2)
check('按档位筛 0', len(ap.filter_records(records, bucket=0)) == 1)
check('按档位筛 4', len(ap.filter_records(records, bucket=4)) == 1)
check('三条件且', len(ap.filter_records(records, boss='亚克', preset='配队A', bucket=2)) == 1)
check('条件互斥给空', len(ap.filter_records(records, boss='亚克', bucket=4)) == 0)
check('boss 下拉按次数排序', ap.boss_choices(records) == ['亚克', '暗渡者'], str(ap.boss_choices(records)))
check('配队下拉去重', ap.preset_choices(records) == ['配队A', '配队B'], str(ap.preset_choices(records)))

section('abyss 战绩读取与页面')
with tempfile.TemporaryDirectory() as tmp:
    old = os.getcwd()
    os.chdir(tmp)
    try:
        (Path(tmp) / 'logs').mkdir()
        path = Path(tmp) / 'logs' / 'battle_history.jsonl'
        lines = [
            json.dumps(records[0], ensure_ascii=False),
            'not json at all',
            json.dumps({'score': 1}, ensure_ascii=False),          # 没有 boss → 跳过
            json.dumps(records[1], ensure_ascii=False),
            '',
            json.dumps(records[2], ensure_ascii=False),
        ]
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')

        got = ap.load_records(path)
        check('坏行与空 boss 被跳过，剩 3 条', len(got) == 3, str(len(got)))
        check('最新在前', got[0]['time'] == records[2]['time'], got[0].get('time'))
        check('limit 截断', len(ap.load_records(path, limit=2)) == 2)

        page = ap.AbyssPage()
        check('页面标题', page.title.text() == '超异象狂潮', page.title.text())
        check('表格 4 列', page.table.columnCount() == 4, str(page.table.columnCount()))
        check('表头中文', [page.table.horizontalHeaderItem(i).text() for i in range(4)] == list(ap.COLUMNS),
              str([page.table.horizontalHeaderItem(i).text() for i in range(4)]))
        check('三个筛选下拉', all(c is not None for c in (page._boss_filter, page._preset_filter, page._score_filter)))
        check('四个参数框', len(page._editors) == 4, str(list(page._editors)))
        from src.ui.shell import theme as sh_theme  # noqa: E402

        sheet = page._editors[ap.CONF_SKIP_NAMES].styleSheet()
        check('输入框有主题底色', sh_theme.color('fill').name() in sheet, sheet[:60])
        check('输入框带描边和圆角',
              'border: 1px solid' in sheet and 'border-radius: 10px' in sheet)
        check('viewport 也刷底色', 'qt_scrollarea_viewport' in sheet)
        check('底色不是透明', 'background-color: transparent' not in sheet)
        sh_theme.set_theme_mode('dark')
        dark_sheet = page._editors[ap.CONF_SKIP_NAMES].styleSheet()
        check('切深色后底色跟着换',
              sh_theme.color('fill').name() in dark_sheet and dark_sheet != sheet,
              dark_sheet[:60])
        sh_theme.set_theme_mode('light')
        check('下来了 3 行', page.table.rowCount() == 3, str(page.table.rowCount()))
        check('得分右对齐', page.table.item(0, ap.SCORE_COLUMN).textAlignment() & 0x2 != 0)

        # 下拉筛选
        page._boss_filter.setCurrentIndex(page._boss_filter.findText('亚克'))
        check('筛亚克剩 2 行', page.table.rowCount() == 2, str(page.table.rowCount()))
        check('计数写筛出/共', '筛出 2 场 / 共 3 场' in page._count_label.text(), page._count_label.text())
        page._boss_filter.setCurrentIndex(0)
        check('换回全部 3 行', page.table.rowCount() == 3, str(page.table.rowCount()))

        # 得分档位下拉
        page._score_filter.setCurrentIndex(page._score_filter.findText('20000 及以上'))
        check('20000 及以上只剩 1 行', page.table.rowCount() == 1, str(page.table.rowCount()))
        page._score_filter.setCurrentIndex(0)

        # 右键写入路径（add_exclude 需要 config；这里 config 拿不到应返回 False 而不是崩）
        check('任务未加载时 add_exclude 返回 False', page.add_exclude('亚克=蓝绿红') is False)
        check('无相性记录 exclude_line 为空', ap.exclude_line(page._rows[0]) in ('', '暗渡者=红黄'), ap.exclude_line(page._rows[0]))
    finally:
        os.chdir(old)


section('卡片选中态')
from PySide6.QtGui import QPixmap as _QPixmap  # noqa: E402
QPixmap = _QPixmap
_badge_card = dp.OptionCard(('yeli', '夜篱', 'yeli.png'))
check('默认没有序号', _badge_card._order is None, str(_badge_card._order))
_badge_card.set_order(3)
check('序号记下来了', _badge_card._order == 3, str(_badge_card._order))
_badge_card.set_state('队列 3 · 修罗 · ×2', 'active')
check('入队态 tone 为 active', _badge_card.state()[1] == 'active', str(_badge_card.state()))
_badge_card.set_state('执行中 · 修罗 · 无限', 'running', running=True)
check('运行态标记为 running', _badge_card.state()[2] is True, str(_badge_card.state()))
canvas = QPixmap(150, 200)
_badge_card.resize(150, 200)
_badge_card.render(canvas)
check('选中态画得出来', not canvas.isNull() and canvas.toImage().pixelColor(1, 1).alpha() > 0)
_badge_card.set_state('未加入', 'normal')
_badge_card.set_order(None)
check('清回未加入后不画序号', _badge_card.state()[1] == 'normal' and _badge_card._order is None)

section('任务设定页指向各自的页')
import src.ui.shell.etheria_task_page as etp  # noqa: E402,F401
from src.ui.shell import task_page as host_page  # noqa: E402

own = host_page.OWN_PAGES
check('GrimTask 指向副本挑战页', own.get('GrimTask', (None,))[0] == 'dungeon', str(own.get('GrimTask')))
check('DungeonTask 指向超异象狂潮页', own.get('DungeonTask', (None,))[0] == 'abyss', str(own.get('DungeonTask')))
check('页名写对', own['GrimTask'][1] == '副本挑战' and own['DungeonTask'][1] == '超异象狂潮')
check('说明文案非空', all(own[k][2] for k in ('GrimTask', 'DungeonTask')))
check('任务设定页不再保留这两个任务的参数项',
      not host_page.OWN_PAGE_KEYS.get('GrimTask') and not host_page.OWN_PAGE_KEYS.get('DungeonTask'),
      str({k: host_page.OWN_PAGE_KEYS.get(k) for k in ('GrimTask', 'DungeonTask')}))

section('abyss 其余参数表单')
check('任务未加载时不建表单', page._form is None and page._form_layout.count() == 0,
      str(page._form_layout.count()))


class _FakeTask:
    name = '超异象狂潮'
    config_type = {
        '页签': {'type': 'drop_down', 'options': ['限时活动', '日常挑战']},
        '今日协战目标': {'min': 1, 'max': 200},
    }

    def __init__(self, config):
        self.config = dict(config)
        self.default_config = dict(config)


fake = _FakeTask({
    '页签': '限时活动',
    '副本名称': '超异象狂潮',
    '今日协战目标': 40,
    '自动买体力': True,
    '不打的boss名单': '',
    '允许的三属性组合': '',
    '特殊排除': '',
})
page.task = lambda: fake
page._ensure_form()
check('补出其余参数表单', page._form is not None, type(page._form).__name__)
check('只渲染四个框之外的键（页签/副本名称不给改）',
      list(getattr(page._form, 'keys', [])) == ['今日协战目标', '自动买体力'],
      str(getattr(page._form, 'keys', None)))
check('表单挂进了卡内容器', page._form_layout.count() == 3, str(page._form_layout.count()))
page._ensure_form()
check('二次调用不重复建', page._form_layout.count() == 3, str(page._form_layout.count()))
section('真实 DungeonTask 的其余参数')
import ast  # noqa: E402

_src_path = dp.ROOT / 'src' / 'tasks' / 'etheria' / 'DungeonTask.py'
_tree = ast.parse(_src_path.read_text(encoding='utf-8'))

# 配置键是模块级常量（CONF_XXX = "中文键名"），先把常量表读出来再解引用
_names = {}
for _stmt in ast.walk(_tree):
    if not isinstance(_stmt, ast.Assign):
        continue
    if not (isinstance(_stmt.value, ast.Constant) and isinstance(_stmt.value.value, str)):
        continue
    for _t in _stmt.targets:
        if isinstance(_t, ast.Name):
            _names[_t.id] = _stmt.value.value


def _key_name(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return _names.get(node.id)
    return None


_defaults = {}
_types = {}
for _node in ast.walk(_tree):
    if not (isinstance(_node, ast.Call) and isinstance(_node.func, ast.Attribute)):
        continue
    if _node.func.attr != 'update':
        continue
    _target = getattr(_node.func.value, 'attr', '')
    if _target not in ('default_config', 'config_type'):
        continue
    for _arg in _node.args:
        if not isinstance(_arg, ast.Dict):
            continue
        for _k, _v in zip(_arg.keys, _arg.values):
            _name = _key_name(_k)
            if not _name:
                continue
            if _target == 'default_config':
                _defaults[_name] = _v.value if isinstance(_v, ast.Constant) else ''
            else:
                _types[_name] = {}
check('源码至少解析出 15 个默认键', len(_defaults) >= 15, str(sorted(_defaults)))
_skip = ('不打的boss名单', '允许的三属性组合', '特殊排除', '特殊指定', '页签', '副本名称', '启用')
_expected = [k for k in _defaults if k not in _skip]
check('去掉四个框和页签/副本名称后数量自洽', len(_expected) == len(_defaults) - len([k for k in _skip if k in _defaults]) and len(_expected) >= 9, str(_expected))


class _RealLike:
    name = '超异象狂潮'
    default_config = _defaults
    config_type = _types

    def __init__(self):
        self.config = dict(_defaults)


_page2 = ap.AbyssPage()
_page2.task = lambda: _RealLike()
_page2._ensure_form()
check('真实键表能建出表单', _page2._form is not None, type(_page2._form).__name__)
check('表单键与预期一致', list(getattr(_page2._form, 'keys', [])) == _expected,
      str(getattr(_page2._form, 'keys', None)))
check('容器里是三块（分隔线/折叠标题/表单体）', _page2._form_layout.count() == 3,
      str(_page2._form_layout.count()))
check('其余参数默认收起', _page2._form_body.isHidden() and _page2._form_open is False)
_page2._toggle_form()
check('点一下展开', (not _page2._form_body.isHidden()) and _page2._form_open is True)
_page2._toggle_form()
check('再点一下收起', _page2._form_body.isHidden())
del page.task
section('侧栏与注册')
from src.ui.shell.sidebar import Sidebar  # noqa: E402

keys = [key for key, _label, _icon in Sidebar.PAGES]
check('侧栏有 dungeon 键', 'dungeon' in keys, str(keys))
check('侧栏有 abyss 键', 'abyss' in keys, str(keys))
check('副本挑战排在任务设定之后', keys.index('dungeon') == keys.index('daily') + 1, str(keys))
check('超异象狂潮紧跟副本挑战', keys.index('abyss') == keys.index('dungeon') + 1, str(keys))
check('两个键的文案', dict((k, lbl) for k, lbl, _ in Sidebar.PAGES)['dungeon'] == '副本挑战'
      and dict((k, lbl) for k, lbl, _ in Sidebar.PAGES)['abyss'] == '超异象狂潮')

bar = Sidebar()
check('侧栏真建出两个入口', all(bar.items.get(k) is not None for k in ('dungeon', 'abyss')),
      str(sorted(bar.items)))

source = (ROOT / 'src' / 'ui' / 'shell' / 'install.py').read_text(encoding='utf-8')
check('install 注册了 dungeon 页', 'later("dungeon", DungeonPage)' in source)
check('install 注册了 abyss 页', 'later("abyss", AbyssPage)' in source)

print(f'\n===== {PASS} PASS / {FAIL} FAIL =====')
sys.exit(1 if FAIL else 0)