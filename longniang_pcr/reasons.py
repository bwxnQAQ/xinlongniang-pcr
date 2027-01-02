"""停下、出错的时候告诉玩家三样：出了什么事、可能的原因、怎么办（2027-01-01 17:46 用户定的：「每次报错把可能的原因写上」）。

出了什么事写在报错的地方（数字、名字那里才知道）；可能的原因和怎么办放在这里，一个标签一对，报错的地方写上标签就行：
    raise Halt("到点击次数上限了（600 次）", "limit_taps")
打出来是：
    停下了：到点击次数上限了（600 次）
      可能的原因：……
      怎么办：……
写的时候：最常见的放前面；拿不准的就是「可能」，不写成一定；怎么办要写到点哪个按钮、勾哪一项。英文原文、代码、出错的位置放在最后（排查用）。
以后新加的报错也要有：自测 test_reasons.py 会查每一处 Halt、halt(…) 都对得上这里的一条。

只用 Python 自带的东西（界面、装环境的脚本也要用它）。
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterable

RESUME = "勾上「接着打进行中的一局」再开始"
REPORT = "一直这样就点「导出排查包」发过来"
MOVED = "这段时间有人动过模拟器"
VC = "微软的 VC++ 运行库（https://aka.ms/vc14/vc_redist.x64.exe）"
NO_OCR = ("第一次准备运行环境的时候没装全；杀毒软件删了里面的文件；电脑上的 VC++ 运行库太旧",
          "关掉工具，删掉 %LOCALAPPDATA%\\xinlongniang-pcr\\deps_ok.json，再双击 新龙娘pcr.exe，它会检查一遍、把缺的装上（要联网）；"
          f"还不行就装一次{VC}，重启电脑再试")
RUNNING_LAP = ("上一次停下的时候这一局没打完；或者这一局是你自己开的",
               f"想让工具接着打就{RESUME}；不想要这一局就在地图上点「撤退（无报酬）」，再重新开始")
STUCK_TAP = ("游戏或者模拟器卡了一下，点的没反应；有看不清的弹窗盖在上面；" + MOVED,
             f"看一眼游戏能不能点，把弹窗关掉，{RESUME}；{REPORT}")
CANT_READ = ("有弹窗、闪光盖着那几个字；模拟器的分辨率不是 1920×1080；游戏更新以后这一页变了样子",
             f"把挡着的关掉，{RESUME}；{REPORT}")

# 标签 → （可能的原因, 怎么办）
WHY: dict[str, tuple[str, str]] = {
    # ---- 运行器 ----
    "limit_time": ("这一局来回重打了很多次，或者在哪里一直转，用的时间太久了", f"看一眼游戏停在哪，没问题就{RESUME}；{REPORT}"),
    "limit_taps": ("这一局来回重打了很多次，或者卡在哪里一直在点", f"看一眼游戏停在哪，没问题就{RESUME}；{REPORT}"),
    "unknown": ("有没见过的弹窗、公告、讲解盖着；游戏更新以后这一页变了样子；模拟器的分辨率不是 1920×1080",
                f"自己把这个画面点过去，再{RESUME}。截图已经存下来了，点「导出排查包」发过来就能把它认下来"),
    "stuck": ("游戏或者模拟器卡住了；网络断了，一直在转「数据连接中」", f"看一眼游戏能不能点，不能就重启游戏、回到迷宫首页，再{RESUME}"),
    "hand_over": ("这一步工具拿不准，没有替你点", f"自己在游戏里点好，再{RESUME}；{REPORT}"),
    # ---- 挂机恢复 ----
    "afk_episodes": ("网络一直不稳；模拟器或者游戏反复闪退；别的设备也在登录这个账号，两边互相顶下线",
                     f"看看网络和模拟器，别的设备先退出游戏，再{RESUME}"),
    "afk_blind": NO_OCR,
    "afk_download": ("网络慢；游戏刚更新过，要下的东西多", f"等游戏自己下完、进到主页，再{RESUME}"),
    "afk_maintain": ("游戏在维护，或者有新的客户端要装", f"等维护结束；要更新客户端就在模拟器里更新好、进到主页，再{RESUME}"),
    "afk_login": ("账号在别的设备上登录过、登录过期了；游戏要你验证身份；误点到了要花钱的地方", f"自己在游戏里登录、验证好（或者把它关掉），回到主页，再{RESUME}"),
    "afk_net": ("网络断断续续；加速器、代理掉线了；游戏的服务器在维护", f"检查一下网络，在游戏里点一下看能不能连上，再{RESUME}"),
    "afk_acts": ("活动弹窗、公告太多；卡在一个没见过的画面上", f"自己点回主页或者迷宫首页，再{RESUME}；{REPORT}"),
    "relaunch_max": ("游戏一直闪退；模拟器的内存不够；MuMu 或者显卡驱动有问题",
                     f"把 MuMu 整个退出再打开，手动开一次游戏看进不进得去，再{RESUME}"),
    "relaunch_failed": ("模拟器关掉了，或者正在更新、重启", f"打开 MuMu、打开公主连结，回到主页，再{RESUME}"),
    # ---- 小循环 ----
    "unexpected": (MOVED + "，画面不在工具记着的地方了；游戏里本来就有一局打到一半", f"让游戏停在迷宫首页或者那一局的地图上，再{RESUME}；{REPORT}"),
    "same_page": ("按钮是灰的，点了没用；网络卡住了，游戏没反应；有看不清的弹窗盖着", f"看一眼画面，自己点过这一步，再{RESUME}；{REPORT}"),
    # ---- 出发 ----
    "no_pass": ("今天的迷宫通行证用完了", f"等通行证回来再开始；迷宫里有没打完的一局的话，{RESUME}，那一局不用再花通行证"),
    "no_running_lap": ("勾了「接着打进行中的一局」，可游戏里没有打到一半的", "等通行证回来，把「接着打进行中的一局」去掉再开始"),
    "rejoin_failed": ("网络慢，点了没反应；原来那一局已经结束了", f"自己点一次「出发」看看：回到了原来的地图就{RESUME}，到了选公会的页面就照常开始"),
    "lap_gone": ("那一局在掉线、换日的时候已经结束了，或者你在别的设备上打完、撤退了", "直接再点一次开始，就是新的一局"),
    "unexpected_home": (MOVED + "，离开了迷宫", f"回到迷宫首页，再{RESUME}"),
    "unexpected_adventure": (MOVED + "，离开了迷宫", f"回到迷宫首页，再{RESUME}"),
    "guild_not_found": ("公会的名字被挡住了、没读出来；读字的组件没装好", "自己把要打的公会滑到看得见的位置（别点进去），再开始；" + REPORT),
    "pick3_count_unreadable": CANT_READ,
    "pick3_card_lost": ("名单翻动过，或者那张卡被闪光盖住了；" + MOVED, f"不用选人，{RESUME}，会重新看一遍名单"),
    "pick3_unknown": ("国服新出的角色工具还不认识；名单被弹窗、闪光盖着", f"自己选好开局三人、点「去邀请」，再{RESUME}；然后更新新龙娘pcr"),
    "running_lap": RUNNING_LAP,
    "daychange": ("没勾「换日 / 掉线后自己走回迷宫」", f"自己点「确认」、重新进游戏回到迷宫首页，再{RESUME}；以后挂着过夜就把「换日 / 掉线后自己走回迷宫」勾上"),
    "daychange_blind": NO_OCR,
    # ---- 地图 ----
    "map_no_glow": ("地图被拖到别处去了；有弹窗盖着；这一格的内容还没点完", f"把地图拖回人物那里、弹窗点掉，再{RESUME}"),
    "end_not_mine": ("首领战打输以后，「结束」是你点的", f"想撤退就自己点「撤退（无报酬）」；想接着打就点「取消」，再{RESUME}"),
    "end_without_refund": ("这一局已经打过最终首领；有东西盖住了那行字", "自己看清楚再点：写着「将返还迷宫通行证」的才不花门票"),
    "move_type_unreadable": CANT_READ,
    "survey_manual": ("单步模式里这一下选了自己拖", "这一步让工具拖，或者回到地图再来一次"),
    "survey_home": ("有人同时在拖地图；电脑太卡，拖一下挪的距离不对", f"把地图拖回人物那里，再{RESUME}，看全图的时候别动模拟器"),
    "status_unread": (MOVED + "（拖了列表、关了窗口）；有遗物的名字被挡住、或者读错了", f"「现在的状况」还开着就关掉它，再{RESUME}，读的时候别动模拟器；{REPORT}"),
    "status_blind": NO_OCR,
    # ---- 战斗 ----
    "relics_unsure": (MOVED + "，直接走到了这一场战斗前面", f"点「查看地图」回到地图，再{RESUME}，会先把遗物重新看一遍"),
    "ready_no_team": STUCK_TAP,
    "battle_gone": ("打完以后网络断了；弹出了没见过的画面", f"看一眼游戏，点到地图上，再{RESUME}；{REPORT}"),
    "battle_long": ("游戏卡在某个角色的大招动画上；没开四倍速、全 SET；电脑太卡，战斗跑得慢", f"手动点一下画面看能不能跳过，这一场打完以后再{RESUME}"),
    # ---- 编队 ----
    "team_without_battle": STUCK_TAP,
    "team_start_failed": ("队伍里有人上不了场；有一队是空的；有弹窗盖着「战斗开始」", f"自己点一次「战斗开始」看看游戏怎么说，再{RESUME}；{REPORT}"),
    "team_back_stuck": STUCK_TAP,
    "team_wipe_stuck": STUCK_TAP,
    "team_clear_stuck": STUCK_TAP,
    "team_tab_stuck": STUCK_TAP,
    "team_scroll_stuck": ("名单拖了没动：有弹窗盖着，或者电脑太卡；" + MOVED, f"点「取消」退出编队，再{RESUME}"),
    "team_no_cards": ("名单被弹窗、闪光盖着；这一局加入的都是工具还不认识的新角色", f"自己编好队打完这一场，再{RESUME}；然后更新新龙娘pcr"),
    "team_no_answer": ("模拟程序算不出这一场（新角色、新敌人它还不支持）；输过的队都排除以后，凑不出别的队了", f"自己编一队打完这一场，再{RESUME}；{REPORT}"),
    "team_tap_no_effect": ("电脑太卡，点的那一下游戏没收到；这个角色编在别的队伍里；" + MOVED, f"点「取消」退出编队，再{RESUME}"),
    "team_card_lost": ("名单翻动过；卡被闪光盖住了；" + MOVED, f"点「取消」退出编队，再{RESUME}"),
    "team_card_hidden": ("电脑慢，点完以后的闪光一直没散", f"点「取消」退出编队，再{RESUME}"),
    "team_empty": ("名单上的人都没点上去：电脑太卡，或者有弹窗盖着", f"点「取消」退出编队，再{RESUME}；{REPORT}"),
    "team_ime": ("MuMu 弹出来的输入法挡住了", f"在模拟器里把输入法收起来，点「取消」退出编队，再{RESUME}"),
    "sort_stuck": STUCK_TAP,
    "unit_info": ("电脑太卡，点一下被游戏当成了长按", f"关掉别的占电脑的程序、性能选项选低一点，再{RESUME}"),
    "equip_back_stuck": STUCK_TAP,
    "exset_unclear": CANT_READ,
    "exset_blocked": ("画面上写着登录、付费这类字，工具不碰", "自己把它关掉，回到主页，再开始"),
    "exset_lost": ("网络慢，页面还没换过去；有弹窗盖着", "把弹窗关掉、游戏停在主页，再开始；不想弄就把「编完队自动装备特别装备」去掉"),
    "exset_missing": ("游戏更新以后这一项换了位置、换了名字", "自己去游戏的「设定 → 角色 → 特别装备」把「特别装备一键装备时的排除设定」改成「关闭」，再开始；" + REPORT),
    "exset_failed": ("点的那一下没反应；冒出了没见过的框", "自己去游戏的「设定 → 角色 → 特别装备」把「特别装备一键装备时的排除设定」改成「关闭」，再开始"),
    # ---- 事件、奖励、结算 ----
    "event_unsure": ("这个事件工具还没见过，不敢乱选", f"自己选一项，回到地图以后再{RESUME}。画面已经存下来了，点「导出排查包」发过来就能认下来"),
    "event_no_button": CANT_READ,
    "event_options": ("有闪光、弹窗盖住了其中一个按钮；游戏更新以后这个事件的选项变了", f"自己选一项，回到地图以后再{RESUME}；{REPORT}"),
    "event_pick": ("游戏更新以后这个事件的选项变了", f"自己选一项，回到地图以后再{RESUME}；{REPORT}"),
    "choice_no_button": CANT_READ,
    "chest_stuck": ("网络慢，宝箱还没开出来", "自己点开宝箱、点「确认」。这一局已经结算了，下一局照常开始"),
    # ---- 扫描 ----
    "no_ocr": NO_OCR,
    "no_touch": ("MuMu 刚打开、安卓还没启动完；MuMu 更新以后接口变了；MuMu 安装文件夹里的接口文件被删了",
                 "把 MuMu 整个退出（右下角托盘里也退掉）再打开，等安卓桌面出来以后再试；还不行就把 MuMu 更新到最新版。上面带「!」的几行写着试过哪些"),
    "tutorial": ("这个账号第一次碰到某个功能，游戏在讲解，要你自己点", "在游戏里把讲解点完，再点「扫描角色和练度」里的「继续扫描」——会从停下的地方接着扫"),
    "scan_bug": ("工具自己的毛病：它想点一个扫描时不许点的地方，被拦下了", "点「导出排查包」发过来"),
    "scan_list": ("游戏停在「角色」列表，没停在某个角色上", ""),
    "scan_elsewhere": ("游戏没停在「角色」列表或者某个角色的强化页；有弹窗、公告、讲解盖着；装了好几个公主连结，开着的不是要扫的那个；分辨率不是 1920×1080",
                       "把挡着的关掉，游戏停在「角色」列表或者某个角色的强化页，再来一次"),
    "scan_moved": ("扫描的时候有人动了模拟器、返回了上一页", "别动模拟器，再来一次"),
    "scan_icon": ("左下角的头像被弹窗、讲解盖着；分辨率不是 1920×1080", "把挡着的关掉，再来一次；" + REPORT),
    "scan_same": ("有弹窗、讲解挡住了；网络卡住了，点 ▶ 没反应", "把挡住的东西关掉（游戏别换角色），再点「扫描角色和练度」里的「继续扫描」——从停下的地方接着扫，读过的不重读"),
    "scan_unread": ("有东西一直盖着名字和头像；读字的组件是旧版的；分辨率不是 1920×1080", "把挡着的关掉，分辨率改成 1920×1080，再来一次；" + REPORT),
    # ---- 连模拟器 ----
    "no_mumu": ("没装 MuMu，或者装的是别的模拟器；装在了很少见的位置", "装 MuMu 模拟器 12，打开它、打开公主连结，再来一次；装了还找不到就点「导出排查包」发过来"),
    "no_adb_exe": ("MuMu 没装全；杀毒软件把 adb.exe 删了", "在杀毒软件里把它恢复、把 MuMu 的文件夹设成信任；或者重装 MuMu"),
    "not_running": ("MuMu 没开着", "打开 MuMu、打开公主连结，停到该停的画面，再来一次"),
    "adb_refused": ("MuMu 没开着，或者刚打开、安卓还没启动完；在 MuMu 设置里改了「ADB 调试」以后没有重启模拟器；别的模拟器、手机助手自带的 adb 在抢",
                    "等安卓桌面出来以后再试；还不行就把 MuMu 整个退出再打开，把别的模拟器和手机助手关掉"),
    "no_picture": ("模拟器最小化了、卡住了，或者正在启动", "把模拟器窗口打开放着，能看到游戏画面了再来一次；还不行就把 MuMu 整个退出再打开"),
    "picture_lost": ("模拟器卡死了、关掉了，或者正在更新", f"看一眼 MuMu 还能不能点，不能就把它退出再打开，回到迷宫首页，再{RESUME}"),
    # ---- 模拟程序、判断 ----
    "no_sim": ("PCRCalculator 的模拟程序没开起来", "点界面上方「模拟」那一行重新启动它，那里写着为什么没起来"),
    "sim_gone": ("模拟程序自己退出了：内存不够（它要好几 GB），或者杀毒软件拦了它", f"关掉占内存的程序，点界面上方「模拟」那一行重新启动它，好了以后再{RESUME}"),
    "sim_silent": ("电脑太忙，模拟程序算不过来；它卡住了", f"关掉别的占电脑的程序，点界面上方「模拟」那一行重新启动它，好了以后再{RESUME}"),
    "bug": ("工具自己的毛病", "点「导出排查包」发过来"),
}


class Told(Exception):
    """带着「可能的原因」「怎么办」的错。str(e) 还是「出了什么事」那一句。"""

    def __init__(self, what: str = "", tag: str = "", why: str = "", fix: str = ""):
        super().__init__(what)
        a, b = find(tag)
        self.tag, self.why, self.fix = tag, why or a, fix or b


def find(tag: str) -> tuple[str, str]:
    return WHY.get(str(tag or ""), ("", ""))


def first(text: Any) -> str:
    """只要第一行（后面的几行是排查用的原文）。"""
    return str(text or "").strip().split("\n", 1)[0].strip()


def gist(text: Any) -> str:
    """只要「出了什么事」那一句：第一行里「可能的原因」前面的（放进别的报错里用，原因和办法那边另外说）。"""
    return first(text).split("可能的原因：", 1)[0].rstrip("。； ")


def lines(e: BaseException | None, before: str = "") -> list[str]:
    """报错下面跟着的那几行。before：这一次运行里看到的、最要紧的那条线索（比如「你动过模拟器」），放在可能的原因前面。"""
    why, fix = str(getattr(e, "why", "") or ""), str(getattr(e, "fix", "") or "")
    out = []
    if before or why:
        out.append("可能的原因：" + "；".join(x for x in (before, why) if x) + "。")
    if fix:
        out.append("怎么办：" + fix + ("" if fix.endswith(("。", "！", "？")) else "。"))
    return out


def tell(say: Callable[[str], Any], e: BaseException, head: str = "停下了", before: str = "") -> None:
    """照上面的样子打出来。"""
    say(f"\n  {head}：{e}")
    for line in lines(e, before):
        say("    " + line)


# ---------------------------------------------------------------- 没料到的错（Python 自己抛的）
def of_exception(e: BaseException) -> tuple[str, str]:
    """工具没料到的错：照错误的种类说可能的原因和怎么办。认不出的种类就是工具自己的毛病。"""
    name, text = type(e).__name__, str(e)
    if isinstance(e, MemoryError) or "Insufficient memory" in text or "bad allocation" in text or "Failed to allocate" in text:
        return "电脑的内存不够了（MuMu、模拟程序各要好几 GB）", "关掉别的占内存的程序，再试一次；内存一共只有 8 GB 的话，性能选项选低一点"
    if isinstance(e, ImportError):
        return "运行环境没装全，或者杀毒软件删了里面的文件", NO_OCR[1]
    if isinstance(e, OSError):
        code = getattr(e, "winerror", None) or getattr(e, "errno", None)
        if code in (28, 112, 39):
            return "硬盘满了，写不进去", "清出几 GB 的空间再试"
        if isinstance(e, PermissionError) or code in (5, 13, 32, 33):
            return "这个文件正被别的程序占着，或者杀毒软件不让改", "关掉可能占着它的程序（解压软件、网盘同步、第二个新龙娘pcr），把新龙娘pcr 的文件夹加进杀毒软件的信任区，再试一次"
        if isinstance(e, FileNotFoundError) or code in (2, 3):
            return "工具自己的文件少了：没解压全、被挪走了，或者被清理软件、杀毒软件删了", "重新下载新龙娘pcr、整个解压出来再试（账号数据在 data 文件夹里，先留好）"
        if isinstance(e, (ConnectionError, TimeoutError)) or name in ("URLError", "HTTPError", "timeout"):
            return "网络断了，或者连不上那边的服务器", "检查一下网络（需要的话开着代理），再试一次"
    return "工具自己的毛病：碰到了没想到的情况", "点「导出排查包」发过来（出错的位置已经记在里面了）；可以先再开始一次看看"


def of_error(what: str, e: BaseException, pair: tuple[str, str] | None = None) -> str:
    """一句话说完（弹窗、界面上那一行用）：出了什么事、可能的原因、怎么办，英文原文放最后。"""
    why, fix = pair or of_exception(e)
    return f"{what}。可能的原因：{why}。怎么办：{fix}。（原文：{type(e).__name__}: {clean(e)}）"


TRACE_END = re.compile(r"^(?:[A-Za-z_]\w*\.)*([A-Z]\w*(?:Error|Exception|Interrupt|Exit|Timeout))(?::\s*(.*))?$")


def of_traceback(said: Iterable[str]) -> list[str]:
    """程序还没来得及说自己的话就退出了（比如一启动就少组件）：输出里只有 Python 自己写的一段英文。照它最后一行说可能的原因和怎么办。"""
    import builtins

    rows = [str(x).rstrip() for x in said]
    at = max((i for i, ln in enumerate(rows) if ln.strip().startswith("Traceback (most recent call last)")), default=-1)
    if at < 0:
        return []
    for ln in reversed(rows[at:]):
        m = TRACE_END.match(ln.strip())
        if not m:
            continue
        cls = getattr(builtins, m.group(1), None)
        try:
            e = cls(m.group(2) or "") if isinstance(cls, type) and issubclass(cls, BaseException) else Exception(m.group(2) or "")
        except TypeError:                         # 有的错要好几个参数才造得出来
            e = Exception(m.group(2) or "")
        why, fix = of_exception(e)
        return ["  × 程序没能跑起来，中途退出了。", f"    可能的原因：{why}。", f"    怎么办：{fix}。", f"    （排查用：{clean(ln)}）"]
    return []


def of_network(e: BaseException, where: str = "GitHub") -> tuple[str, str] | None:
    """下载的时候出的错。不是网络的事返回 None。"""
    name, text = type(e).__name__, str(e)
    code = getattr(e, "code", None)
    if name == "HTTPError" and code in (403, 429):
        return f"{where} 说查得太频繁了；或者公司、学校的网络拦住了它", "过一会儿再点；用的是公司、学校的网络就换一个网络，或者开着代理"
    if name == "HTTPError" and code == 404:
        return f"{where} 上没有这个文件了（这一版被撤掉了）", "过几天再点；急着用就用「本地导入」"
    if isinstance(e, (ConnectionError, TimeoutError)) or name in ("URLError", "HTTPError", "timeout", "IncompleteRead", "RemoteDisconnected", "SSLError") \
            or "下载的大小不对" in text:
        return f"连不上 {where}，或者下到一半断了（国内常常连不上）", "开着代理（全局 / 系统代理）再点一次；一直不行就用「本地导入」：点开以后照上面写的去下载那个压缩包"
    return None


def of_warm(why: str) -> str:
    """热身里有几场没打成：接在后面的那几句。why = 最近一次没下成的原文。"""
    return ("要用的资源没下下来。可能的原因：网络时断时续；代理没开，或者连不上日服的服务器。"
            "怎么办：开着代理，关掉再打开一次新龙娘pcr，会接着下没下成的。" + (f"（排查用：{why}）" if why else ""))


# ---------------------------------------------------------------- 整个程序被系统关掉（界面上看到的「代码 N」）
CRASH = 0xC0000005                 # 3221225477：内存访问出错
CODES: dict[int, tuple[str, str, str]] = {
    0xC0000135: ("少了系统的运行库，程序起不来", "电脑上没有微软的 VC++ 运行库，或者太旧", f"装{VC}，重启电脑再试"),
    0xC0000017: ("内存不够，被系统关掉了", "MuMu、模拟程序各要好几 GB 内存", "关掉别的占内存的程序再试；性能选项选低一点"),
    0xC00000FD: ("程序自己崩掉了", "工具自己的毛病", "点「导出排查包」发过来"),
    0xC0000409: ("程序自己崩掉了", "显卡驱动、杀毒软件插进来的模块，或者读字的组件出了错", f"装一次{VC}，更新显卡驱动，重启电脑再试；{REPORT}"),
    0xC000013A: ("被关掉了", "电脑关机、注销，或者有人在任务管理器里结束了它", "再开始一次就行"),
    0x40010004: ("被关掉了", "电脑关机、注销", "再开始一次就行"),
}


def crash_place(said: Iterable[str]) -> str:
    """Python 崩的时候自己会写停在哪（faulthandler：「Windows fatal exception: access violation」和后面的 File "…"）。
    返回 reader（加载 / 用读字组件的时候）/ mumu（调 MuMu 接口的时候）/ other（别处）/ ""（没写）。"""
    text = "\n".join(said)
    i = text.rfind("fatal exception")
    if i < 0:
        return ""
    stack = [ln.strip().lower().replace("/", "\\") for ln in text[i:].splitlines()[1:] if ln.strip().startswith("File ")]
    for ln in stack:                                  # 从崩的地方往外看：先碰到谁就是谁
        if "onnxruntime" in ln or "rapidocr" in ln or "\\ops\\ocr.py" in ln:
            return "reader"
        if "nemu_ipc" in ln or "\\ops\\device\\" in ln:
            return "mumu"
    return "other"


def of_code(code: int, said: Iterable[str] = ()) -> list[str]:
    """一项功能的程序没有正常结束、也没留下自己的话：给人看的几行。0 和 1 不用说（1 是工具自己停下的，上面已经写了为什么）。"""
    n = int(code) & 0xFFFFFFFF if code < 0 and code < -255 else int(code)
    if n in (0, 1):
        return []
    what, why, fix = CODES.get(n, ("程序没有正常结束", "被杀毒软件拦了，或者电脑关机、注销", f"再开始一次；{REPORT}"))
    if n == CRASH:
        where = crash_place(said)
        what = "程序自己崩掉了" + {"reader": "（停在加载读字的组件上）", "mumu": "（停在 MuMu 的接口上）"}.get(where, "")
        if where == "reader":
            why, fix = ("电脑上微软的 VC++ 运行库太旧，读字的组件用不了；也可能是 MuMu 带着一份旧的",
                        f"装{VC}，重启电脑再试；还是这样就把 MuMu 更新到最新版")
        elif where == "mumu":
            why, fix = "MuMu 的接口出了错：MuMu 太旧、正在更新，或者刚被关掉", "把 MuMu 更新到最新版，整个退出再打开，再试一次；" + REPORT
        else:
            why, fix = f"显卡驱动、杀毒软件插进来的模块，或者电脑上的 VC++ 运行库太旧", f"装一次{VC}，重启电脑再试；{REPORT}"
    return [f"  × {what}。", f"    可能的原因：{why}。", f"    怎么办：{fix}。", f"    （排查用：代码 {n}" + (f" = 0x{n:08X}" if n > 255 else "") + "）"]


def clean(text: str) -> str:
    """一句话里去掉网址后面的参数、太长的截短（放进一行里用）。"""
    return re.sub(r"\s+", " ", str(text or "")).strip()[:300]
