"""扫描角色和练度：读出账号里有哪些角色和练度、公主骑士强化、★5 特别装备、阿尔法强化，写进选中的练度
（data/account*.json，PCRCalculator 的字段；练度见 longniang_pcr/account/profiles.py）。
怎么扫见 longniang_pcr/account/scan.py，怎么转成账号数据见 longniang_pcr/account/convert.py。

只翻页签、换角色、看强化详情；任何强化 / 装备 / 购买 / 扭蛋的按钮都不碰。
2026-12-06 起扫描都是快速扫描（用户定）：每个角色只翻才能开花、专用装备两页；技能等级按角色等级写，装备每个品级只看第一个角色、同品级的都按它写。
四项按顺序做：角色练度 → 公主骑士强化 → ★5 特别装备 → 阿尔法强化。角色转完一圈就先把账号数据写上，后面三项读成一项改一项；
中途停下（出问题、按了停止）记下进度，「继续扫描」从停下的地方接着来、只补没做完的（2026-12-06 用户要的，见 account/progress.py）。

命令行：python tools/scan.py              完整扫描（从头扫四项）
        python tools/scan.py --continue   继续扫描：接着上一次停下的地方
        python tools/scan.py --units      只扫角色练度（别的三项不动）
        python tools/scan.py --one        单个角色练度：只读游戏上停着的这一个角色，四个页签都读（2027-01-02 用户要的）
        python tools/scan.py --one --for-all   读完把它的品级和六格装备用于账号里所有角色
        python tools/scan.py --knight     只读公主骑士强化
        python tools/scan.py --ex5        只读仓库里的 ★5 特别装备
        python tools/scan.py --alpha      只读阿尔法强化
  开发时用：--full（四个页签都翻，技能、装备一个个读）--quick（只读等级品级好感度）--account（只试公主骑士强化，不写）
            [数字 = 最多读几个角色，试的时候用，不记进度] --alpha-all（阿尔法强化按全部点满写）
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr import config, paths, reasons  # noqa: E402
from longniang_pcr.account import convert, knight, profiles, scan  # noqa: E402
from longniang_pcr.account.progress import NAMES, STAGES, Progress  # noqa: E402
from longniang_pcr.account.store import Account  # noqa: E402
from longniang_pcr.ops.device.device import Device, DeviceError  # noqa: E402
from longniang_pcr.ops import ocr  # noqa: E402
from longniang_pcr.ops.faces import FaceBook  # noqa: E402
from longniang_pcr.ops.human import Human, HumanParams  # noqa: E402
from longniang_pcr.ops.runner import Halt  # noqa: E402
from longniang_pcr.ops.stop import HotkeyWatcher, StopFlag, Stopped  # noqa: E402
from longniang_pcr.ops.vision.pages import PageBook  # noqa: E402
from longniang_pcr.sim.simulator import gamedata_for_tools  # noqa: E402
from longniang_pcr.ui import console  # noqa: E402
from longniang_pcr.ui.runlog import RunLog, prune_laps  # noqa: E402

MODES = (("--one", "one"), ("--continue", "continue"), ("--units", "units"), ("--knight", "knight"), ("--ex5", "ex5"), ("--alpha", "alpha"),
         ("--account", "account"))
TITLES = {"full": "完整扫描", "continue": "继续扫描", "units": "只扫角色练度", "one": "单个角色练度", "knight": "只读公主骑士强化", "ex5": "只读 ★5 特别装备",
          "alpha": "只读阿尔法强化", "account": "试公主骑士强化（不写）"}
ONE_LAP = "scan_one"                          # 单个角色练度的记录文件夹单独一个名字：只留最近一次，不把迷宫那几局的记录挤掉
OLD_PROGRESS = paths.PROJECT_ROOT / "logs" / "scan_progress.json"     # V1.03 以前的进度（只有一份、两小时）：用不上了，见到就删


def load_account(path: Path) -> Account | None:
    try:
        return Account.load(path)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_ex5_fit(gd, items: list, log: RunLog) -> None:
    """记录文件夹里另存一份「仓库里每一种 ★5 特别装备 → 能装它的角色」（给人看，判断模块自己按游戏资料分）。"""
    owned = load_account(profiles.active_path())
    units = list(owned.units) if owned is not None else [u.id for u in gd.units.values() if u.playable]
    fits = convert.ex_fits(gd, items, units)
    rows = {}
    for iid, who in sorted(fits.items()):
        x = gd.ex_items.get(iid)
        rows[str(iid)] = {"名字": x.name if x else str(iid), "类别": int(x.category) if x else 0,
                          "几件": sum(1 for it in items if int(it.get("id") or 0) == iid),
                          "能装的角色": [gd.units[u].name if u in gd.units else str(u) for u in who]}
    try:
        (log.dir / "ex5_fit.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        log.say(f"  每一种 ★5 特别装备能装的角色另存在记录文件夹的 ex5_fit.json 里（{len(rows)} 种）。")
    except OSError as e:
        log.say(f"  ! ex5_fit.json 没存上：{e}")


def intro(log: RunLog, mode: str, plan: list[str], fast: bool, quick: bool) -> None:
    """开头说清楚这一次读什么、游戏要停在哪。"""
    say = log.say
    if "units" in plan:
        if quick:
            say("  到「角色强化」页一个一个往后翻，读每个角色的名字、头像、等级、品级、好感度。只点列表里的第一张卡和右边的 ▶，别的都不碰。")
        elif fast:
            say("  角色练度：到「角色强化」页一个一个往后翻，每个角色读等级、品级、好感度，再翻右边的「才能开花」「专用装备」读星级、专武；")
            say("  技能等级按角色等级算；装备每个品级只看第一个角色的，同品级的都按它算（技能没升满、装备和那个角色不一样的角色，模拟会偏乐观）。")
        else:
            say("  角色练度（完整）：到「角色强化」页一个一个往后翻，每个角色读等级、品级、好感度，再翻右边四个页签读星级、专武、技能等级、装备。")
    if "knight" in plan:
        say("  公主骑士强化：进底下的「强化」读属性等级、属性技能（树从上到下看一遍 + 强化详情对账）、大师技能（看「任务」里写的个数）、")
        say("  职能精通（八个职能每个槽都点开看）。只翻页签、拖图、看说明和强化详情，任何强化的按钮都不碰。")
    if "ex5" in plan:
        say("  ★5 特别装备：去「道具 → 特别装备」读仓库里全部 ★5（筛成只看 ★5，一件一件看名字和副属性；分解、卸下、强化、上限解锁、装备、一键分解、锁都不碰）。")
    if "alpha" in plan:
        say("  阿尔法强化：去黎明界读「阿尔法强化」（只拖图看颜色，节点、「批量解锁」「前往可解锁地点」都不点），读完停在迷宫首页。")
    if "units" in plan:
        if not quick:
            say("  三百个角色大约半小时。" if fast else "  三百个角色大约一小时。")
        say("  中途停下（出问题、按了停止）不白扫：角色转完一圈就先写进账号数据；停下了点「继续扫描」，从停下的地方接着来，读过的不重读。")
        if mode == "continue":
            say("  游戏还停在上一次停下的那个角色上就最好（从他接着往后翻）；换过的话会从现在这个角色开始转一圈，读过的认一下就翻过去。")
        else:
            say("  请先把游戏停在「角色」列表，或者某个角色的强化页。")
    elif "knight" in plan:
        say("  请先把游戏停在某个角色的「角色强化」页。")
    elif plan:
        say("  请先把游戏停在底下有导航栏的页面（主页、角色、冒险……）" + ("，或者迷宫首页、阿尔法强化页" if plan == ["alpha"] else "") + "。")


def report_walk(res: scan.ScanResult, log: RunLog, fast: bool, quick: bool) -> None:
    log.say("")
    log.say(f"  一共看了 {len(res.seen)} 个角色，认出 {len(res.seen) - len(res.unknown)} 个，点了 {res.taps} 下，用时 {res.seconds / 60:.1f} 分钟。")
    if res.unknown:
        log.say(f"  没认出来的 {len(res.unknown)} 个（画面存在记录文件夹里）：" + "、".join(s.text or "？" for s in res.unknown[:10]))
    if fast and not quick:
        log.say("  技能等级都按各自的角色等级写了。")
        for rank, (who, eq) in sorted(res.equip_ref.items(), reverse=True):
            n = sum(1 for s in res.seen if s.uid is not None and s.rank == rank)
            text = "".join("·" if e is None else str(e) for e in eq)
            log.say(f"  装备：品级 {rank} 看了「{who}」的（{text}），这个品级的 {n} 个角色都按它写。")


def write_units(res: scan.ScanResult, gd, path: Path, log: RunLog, more: list[str], alpha_all: bool | None) -> None:
    """角色转完一圈：先把角色练度写进账号数据（公主骑士强化、特别装备、阿尔法强化沿用上一份，后面一项一项补）。"""
    prev = load_account(path)
    acc, notes = convert.units_account(prev, res.seen, gd)
    if alpha_all:
        notes += convert.apply_alpha(acc, prev, gd, None, alpha_all=True)
    acc.save(path)
    rest = [NAMES[s] for s in ("knight", "ex5", "alpha") if s not in more]
    log.say(f"  角色练度写进账号数据了：{path.name}（{len(acc.units)} 个角色）。" +
            (f"接着读{'、'.join(NAMES[s] for s in more)}，读成一项改一项。" if more else ""))
    for line in notes:
        log.say("  " + line)
    if rest and prev is None:
        log.say(f"  还没有{'、'.join(rest)}的数据：模拟按零算，会偏低。点「完整扫描」，或者单独点那几项补上。")
    log.event("account_saved", stage="units", file=path.name, units=len(acc.units), notes=notes)


def write_one(s: scan.Seen, gd, path: Path, prog_path: Path, log: RunLog, for_all: bool) -> bool:
    """单个角色练度：读到的写进账号数据（for_all：品级和六格装备再用于所有角色）。写成了返回 True；没写的话账号数据原样不动。"""
    if s.uid is None:
        log.say("  ! 没认出这是哪个角色，账号数据没有动（画面存在记录文件夹里）。")
        log.say("    可能的原因：这个角色刚出，PCRCalculator 的国服数据里还没有；左下角的头像或者名字被什么挡住了。")
        log.say("    怎么办：看一眼游戏画面，把挡着的东西关掉，再点一次「单个角色练度」。")
        return False
    if for_all and not (s.sure and s.rank is not None and s.equip is not None):
        log.say("  ! 品级或者六格装备没读准，不敢用于所有角色，账号数据没有动。")
        log.say("    可能的原因：装备页签没打开，有弹窗盖着；装备图标还没加载出来；扫描的时候换了角色或者翻了页。")
        log.say("    怎么办：让游戏停在这个角色的强化页面，别动它，再点一次「单个角色练度」。")
        return False
    prev = load_account(path)
    acc, notes = convert.one_unit(prev, s, gd, for_all)
    acc.save(path)
    lost = [what for what, ok in (("等级", s.level is not None), ("品级", s.rank is not None), ("好感度", s.love is not None),
                                  ("星级", s.rarity is not None), ("专武", s.ue1 is not None), ("技能", len(s.skills) >= 4),
                                  ("装备", s.equip is not None)) if not ok]
    if lost and s.uid in prev.units:
        log.say(f"  ! {'、'.join(lost)}没读出来，还用账号数据里原来的。可能的原因：那一页没打开，或者有弹窗盖着。怎么办：要补上就再点一次「单个角色练度」。")
    for line in notes:
        log.say("  " + line)
    log.say(f"  写进账号数据了：{path.name}。")
    log.event("account_saved", stage="one", file=path.name, unit=s.uid, for_all=for_all, units=len(acc.units), notes=notes)
    half = Progress.load(prog_path)
    if half is not None:                         # 有扫到一半停下的：那里面记着这个角色的旧数，换成新读的
        half.renew(s.uid, {k: getattr(s, k) for k in scan.DETAIL_KEYS})
    return True


def set_ex5(acc: Account, gd, items: list, why: str) -> list[str]:
    old = len(acc.ex5)
    acc.ex5 = [dict(x) for x in items]
    return [f"★5 特别装备：{old} → {len(items)} 件。{convert.ex5_summary(gd, items)}" + (f"（{why}）" if why else "") + "。"]


def run_stages(sc: scan.Scan, stages: list[str], gd, path: Path, log: RunLog, alpha_all: bool | None, single: bool,
               on_done) -> tuple[list[str], list[str]]:
    """按顺序读这几项（公主骑士强化、★5 特别装备、阿尔法强化），读成一项就把账号数据里的这一项改掉、叫 on_done(这一项)。
    返回（没读成的, 读成了但还没有账号数据、没地方写的）。没读成的账号数据里不动，「继续扫描」再补。
    single：单独点的这一项（改之前照常把旧的另存一份）。"""
    left, nowhere = [], []
    for st in stages:
        ok, change = False, None
        if st == "knight":
            read = sc.read_knight()
            fit = knight.fit(gd, read)
            ok = read is not None and bool(fit.talent_levels or fit.pages is not None or fit.role_mastery)
            if ok:
                change = lambda acc: convert.apply_knight(acc, Account.from_json(acc.to_json()), gd, read)     # noqa: E731
            else:
                log.say("  公主骑士强化没读出来" + ("（没进去）" if read is None else "（几页都没读出东西）") + "。")
        elif st == "ex5":
            res = sc.read_ex5() or {"items": [], "why": "没有游戏资料"}
            items = [x.to_dict() for x in res.get("items") or [] if x.id is not None]
            why = str(res.get("why") or "")
            ok = not why                                 # 读到底了才算读成；读到一半停下的，「继续扫描」再从头读这一项
            had = load_account(path) if items and why else None
            if had is not None and len(had.ex5) >= len(items):
                log.say(f"  ★5 特别装备这一次没读完（读到 {len(items)} 件），账号数据里原来有 {len(had.ex5)} 件：还用原来的。")
            elif items:                                  # 没读完、但比原来的多：先写上
                write_ex5_fit(gd, items, log)
                change = lambda acc: set_ex5(acc, gd, items, why)          # noqa: E731
            elif ok:
                log.say("  一件 ★5 特别装备都没认出来（仓库里没有？）：账号数据里这一项不动。")
        elif st == "alpha":
            if alpha_all:
                ok = True
                change = lambda acc: convert.apply_alpha(acc, None, gd, None, alpha_all=True)      # noqa: E731
            else:
                al = sc.read_alpha()
                ok = al is not None and al.nodes is not None
                if ok:
                    nodes = sorted(int(n) for n in al.nodes)
                    change = lambda acc: convert.apply_alpha(acc, None, gd, nodes)      # noqa: E731
        if change is not None:
            acc = load_account(path)
            if acc is None:
                log.say("  还没有账号数据（先点一次「完整扫描」），这一项只报读到的，不写。")
                nowhere.append(st)
                continue
            for line in change(acc):
                log.say("  " + line)
            acc.save(path, backup=single)
            log.say(f"  {NAMES[st]}写进账号数据了。")
            log.event("account_saved", stage=st, file=path.name)
        if ok:
            on_done(st)
        else:
            left.append(st)
    return left, nowhere


class Unfinished(Exception):
    """角色没转完一圈（到了试的时候给的上限）：不写账号数据，直接收尾。"""


def main() -> int:
    console.setup()
    cfg = config.load()
    args = sys.argv[1:]
    mode = next((m for flag, m in MODES if flag in args), "full")
    for_all = mode == "one" and "--for-all" in args
    if mode == "one":                            # 只有这一个角色的几张图：不算进「只留最近几局」里
        prune_laps(0, force=True, name=ONE_LAP)
    log = RunLog(ONE_LAP, keep=0) if mode == "one" else RunLog("scan", keep=int((cfg.get("logs") or {}).get("keep_laps", 3) or 0))
    log.brief = not bool(cfg.get("detail_output", False))
    log.say("")
    quick = "--quick" in args
    fast = "--full" not in args                  # 快速扫描（2026-12-06 起都这样）；--full 是开发时核对用的完整扫描
    limit = next((int(a) for a in args if a.isdigit()), scan.MAX_CHARS)
    alpha_all: bool | None = True if ("--alpha-all" in args or (cfg.get("account") or {}).get("alpha_all")) else None
    book = profiles.load()
    prof = book.active()
    acc_path, prog_path = book.path(prof), book.progress_path(prof)
    many = len(book.items) > 1
    log.say(f"  新龙娘pcr · 扫描角色和练度 · {TITLES[mode]}" + (f"　（练度「{prof.name}」）" if many else ""))
    OLD_PROGRESS.unlink(missing_ok=True)
    prog: Progress | None = None
    if mode == "continue":
        prog = Progress.load(prog_path)
        if prog is None:
            log.say(f"  {'练度「' + prof.name + '」' if many else ''}没有扫到一半停下的进度：上一次扫完了，或者停下超过 24 小时了。要扫的话点「完整扫描」。")
            log.close()
            return 1
        when = time.strftime("%m-%d %H:%M", time.localtime(float(prog.data["when"])))
        log.say(f"  上一次（{when}）{prog.describe()}。这一次只做没做完的：{prog.left()}。")
        if prog.data.get("stop"):
            log.say(f"  上一次停下的原因：{prog.data['stop']}")
        fast = bool(prog.data.get("fast", True))
        plan = list(prog.plan)
    elif mode in ("full", "units"):
        plan = ["units"] if (mode == "units" or quick) else list(STAGES)
    elif mode in ("knight", "ex5", "alpha"):
        plan = [mode]
    else:
        plan = []
    intro(log, mode, plan, fast, quick)
    if mode == "one":
        fast = False                             # 四个页签都读：技能、装备都读它自己的，不照等级和同品级的算
        log.say("  只读游戏上停着的这一个角色：翻「装备」「才能开花」「专用装备」「技能强化」四个页签，不换角色，任何强化、装备的按钮都不碰。")
        log.say("  读完" + ("更新这个角色，再把它的品级和六格装备用于账号里所有角色（等级、星级、专武、技能不动）。" if for_all
                          else "只更新这一个角色，别的都不动。") + "大约十几秒，扫的时候请别动模拟器。")
        if load_account(acc_path) is None:
            log.say(f"  × {'练度「' + prof.name + '」' if many else ''}还没有账号数据，这一项没地方写：先点一次「完整扫描」，以后再用「单个角色练度」更新。")
            log.close()
            return 1
    if mode == "account":
        log.say("  只试公主骑士强化那一段：读到什么、对账对成什么都打出来，不写账号数据。请先把游戏停在某个角色的「角色强化」页。")
    gd = gamedata_for_tools(cfg, log)
    if gd is None:
        log.say("  × 没有游戏资料：角色名单和编号都出自它（PCRCalculator 的国服数据）。")
        log.say("    可能的原因：PCRCalculator 的模拟程序还没成功开起来过；它的国服数据库没下下来。")
        log.say("    怎么办：点界面上方「模拟」那一行把它开起来，等热身做完，再来一次。")
        log.close()
        return 1
    code = 0
    dev = watcher = None
    faces = FaceBook(paths.PROJECT_ROOT / "data" / "learned" / "faces.json", seed=paths.PROJECT_ROOT / "data" / "faces.json")
    faces.limit(scan.load_units(gd))              # 国服数据库里还没有的角色（提前收着头像的）先不认
    record = mode in ("full", "units", "continue") and not quick and limit >= scan.MAX_CHARS     # 试几个 / 只读等级的不记进度
    touched = [mode == "continue"]               # 进度文件这一次动过没有（动过才在停下时记原因、提「继续扫描」）

    def keep(sc: scan.Scan) -> None:
        """认出 / 读完一个角色：进度记下来（停在谁、走过谁、读过的角色、每个品级看了谁的装备）。"""
        prog.data["units"] = sc.cache
        prog.data["walk"] = {"first": sc.walked["first"], "order": list(sc.walked["order"]), "at": sc.walked["at"]}
        prog.data["equip_ref"] = dict(sc.out.equip_ref)
        prog.save()
        touched[0] = True

    def done(stage: str) -> None:
        if prog is not None:
            prog.finish(stage)
        elif mode in ("knight", "ex5", "alpha"):         # 单独读成了一项：继续扫描那边要是还等着它，划掉
            other = Progress.load(prog_path)
            if other is not None:
                other.finish(stage)

    def hint(why: str, said: bool = False) -> None:
        """停下了：进度里记一笔原因；告诉玩家怎么接着扫。"""
        if prog is None or not touched[0] or not prog.plan or not prog.path.exists():
            return
        prog.data["stop"] = why[:300]
        prog.save()
        if not said:                             # 上面「怎么办」里已经说过点「继续扫描」了就不再说
            log.say("  扫到的都记下了：弄好以后点「扫描角色和练度」里的「继续扫描」，从停下的地方接着扫，读过的不重读"
                    + ("（游戏别换角色最快）。" if "units" in prog.plan else f"（只补{prog.left()}）。"))

    try:
        units = scan.load_units(gd)
        log.say(f"  国服数据（{gd.version}）里玩家能拥有的角色有 {len(units)} 个。")
        ready = ocr.available()                  # 先加载读字的组件、再连 MuMu：MuMu 的接口带着一份旧的运行库时，反过来会让整个程序崩掉（3221225477）
        if ready and mode in ("full", "units", "continue", "one"):
            for line in ocr.old_reader(u.name for u in units.values()):
                log.say("  " + line)
        dev = Device.open(log)
        d = dev.describe()
        for line in dev.hello():
            log.say(line)
        log.event("device", **d)
        if not dev.can_touch:
            raise Halt("MuMu 的触摸接口没连上，这一项做不了", "no_touch")
        stop = StopFlag()
        watcher = HotkeyWatcher(stop, str(cfg.get("stop_key", "F12"))).start()
        human = Human(dev, HumanParams.from_dict(cfg.get("human")), stop)
        if mode in ("full", "units") and record:
            old = Progress.load(prog_path)
            if old is not None:
                log.say(f"  上一次扫到一半停下了（{old.describe()}）。这一次从头扫：那一份进度在第一个角色读完时换成这一次的。")
            prog = Progress.new(prog_path, mode, plan, fast)
        cont = mode == "continue" and prog is not None
        sc = scan.Scan(dev, PageBook(paths.PROJECT_ROOT / "assets" / "pages"), human, log, stop, faces, units,
                       max_chars=limit, full=not quick, account=False, cache=prog.units if cont else None,
                       on_progress=keep if (record and prog is not None) else None, gd=gd, fast=fast, resume=prog.walk if cont else None)
        if cont:
            sc.out.equip_ref.update(prog.data.get("equip_ref") or {})
        if not ready:
            raise Halt("这台电脑上读字的组件没装好，读不了名字和等级" + ocr.why_text(), "no_ocr")
        if mode == "one":
            t0 = time.time()
            s = sc.one()
            if write_one(s, gd, acc_path, prog_path, log, for_all):
                log.say(f"  单个角色练度做完了（{time.time() - t0:.0f} 秒）" + (f"：练度「{prof.name}」" if many else "") + "。")
            else:
                code = 1
        elif mode == "account":                  # 只试公主骑士强化那一段：读到什么、对账对成什么都打出来，不写账号数据
            res = sc.run_account()
            log.say(f"  公主骑士强化读到的：{json.dumps(res.knight, ensure_ascii=False)}")
            fit = knight.fit(gd, res.knight)
            log.say(f"  对账：属性技能 {fit.pages} 页、大师技能 {fit.masters} 个、{'对上了' if fit.exact else '没对上'}。")
            for line in fit.notes:
                log.say("  " + line)
            log.say(f"  点了 {res.taps} 下，用时 {res.seconds:.0f} 秒。这一次没有写账号数据。")
            code = 0 if fit.pages is not None else 1
        else:
            t0 = time.time()
            if "units" in plan:
                res = sc.walk()
                report_walk(res, log, fast, quick)
                if not res.done:
                    log.say("  ! 没有转完一圈，这一次不写账号数据（只读了一半的话，没读到的会被当成没有）。"
                            + ("读过的记下了：点「继续扫描」接着扫。" if touched[0] else ""))
                    raise Unfinished()
                write_units(res, gd, acc_path, log, [s for s in plan if s != "units"], alpha_all)
                done("units")
            left, nowhere = run_stages(sc, [s for s in plan if s != "units"], gd, acc_path, log, alpha_all, mode in ("knight", "ex5", "alpha"), done)
            mins = (time.time() - t0) / 60
            if nowhere and not left:
                log.say(f"  {'练度「' + prof.name + '」' if many else ''}还没有账号数据，读到的没地方写：先点一次「完整扫描」。")
            elif left:
                log.say(f"  ! 这几项这一次没读成：{'、'.join(NAMES[s] for s in left)}——账号数据里这几项还是原来的。")
                log.say("    可能的原因：游戏弹出了讲解、公告，盖住了页面；网络慢、电脑太卡，页面没换过去；读的时候有人动了模拟器。上面写着停在哪一步。")
                if prog is not None:
                    prog.data["stop"] = f"{'、'.join(NAMES[s] for s in left)}没读成"
                    prog.save()
                    log.say("    怎么办：在游戏里弄好以后（把讲解点完、关掉挡着的弹窗），点「扫描角色和练度」里的「继续扫描」，只补这几项，角色不重扫。")
                else:
                    log.say("    怎么办：在游戏里弄好以后（把讲解点完、关掉挡着的弹窗）再点一次这一项。")
                code = 1
            elif plan:
                log.say(f"  {TITLES[mode]}做完了（{mins:.1f} 分钟）" + (f"：练度「{prof.name}」" if many else "") + f"，账号数据在 {acc_path.name}。")
    except Unfinished:
        code = 1
    except Stopped as e:
        log.say(f"\n  已停止：{e}。")
        hint(f"按了停止（{e}）")
    except (Halt, DeviceError) as e:
        reasons.tell(log.say, e)
        hint(str(e), "继续扫描" in e.fix)
        code = 1
    except Exception as e:  # noqa: BLE001 —— 程序自己的错：写进记录再停
        log.crash(e)
        hint(f"程序出错（{type(e).__name__}）")
        code = 1
    finally:
        faces.save()
        if watcher is not None:
            watcher.close()
        if dev is not None:
            dev.close()
    log.say(f"  记录在：{log.dir}")
    log.close()
    return code


if __name__ == "__main__":
    code = main()
    console.pause()
    sys.exit(code)
