#!/usr/bin/env python3
"""Generate the SONiC LAG / LACP introduction deck.

Run from anywhere:
    python scripts/build-lag-ppt.py
"""

import os
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt
from lxml import etree

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
OUT = os.environ.get("PPT_OUT") or os.path.join(_REPO_ROOT, "docs", "lag-lacp.pptx")

W, H = 13.333, 7.5
FONT = "Microsoft YaHei"

NAVY = "0B2545"
BLUE = "1F6FEB"
TEAL = "0E7C66"
AMBER = "A15C07"
INK = "1C2834"
MUTED = "5C6B7A"
LINE = "E4E9F0"
BG = "F4F7FB"
WHITE = "FFFFFF"
SOFT_BLUE = "E8F1FE"
SOFT_TEAL = "E7F6F2"
SOFT_AMBER = "FFF6E6"
SOFT_RED = "FDECEC"


def rgb(value):
    return RGBColor.from_string(value)


def style_run(run, size, bold, color):
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = rgb(color)
    run.font.name = FONT
    rpr = run._r.get_or_add_rPr()
    for tag in ("a:latin", "a:ea", "a:cs"):
        node = rpr.find(qn(tag))
        if node is None:
            node = etree.SubElement(rpr, qn(tag))
        node.set("typeface", FONT)


def box(slide, left, top, width, height, fill, shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.08, line=None):
    shape_obj = slide.shapes.add_shape(
        shape, Inches(left), Inches(top), Inches(width), Inches(height)
    )
    shape_obj.fill.solid()
    shape_obj.fill.fore_color.rgb = rgb(fill)
    if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
        try:
            shape_obj.adjustments[0] = radius
        except Exception:
            pass
    if line is None:
        shape_obj.line.fill.background()
    else:
        shape_obj.line.color.rgb = rgb(line)
        shape_obj.line.width = Pt(1)
    shape_obj.shadow.inherit = False
    return shape_obj


def text(slide, left, top, width, height, lines, align="left", anchor="top", margin=0.04):
    frame_box = slide.shapes.add_textbox(
        Inches(left), Inches(top), Inches(width), Inches(height)
    )
    tf = frame_box.text_frame
    tf.word_wrap = True
    tf.auto_size = None
    tf.margin_left = Inches(margin)
    tf.margin_right = Inches(margin)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    tf.vertical_anchor = {
        "top": MSO_ANCHOR.TOP,
        "middle": MSO_ANCHOR.MIDDLE,
        "bottom": MSO_ANCHOR.BOTTOM,
    }[anchor]
    align_map = {
        "left": PP_ALIGN.LEFT,
        "center": PP_ALIGN.CENTER,
        "right": PP_ALIGN.RIGHT,
    }
    for index, item in enumerate(lines):
        if isinstance(item, str):
            item = {"text": item}
        paragraph = tf.paragraphs[0] if index == 0 else tf.add_paragraph()
        paragraph.alignment = align_map[item.get("align", align)]
        paragraph.space_before = Pt(item.get("before", 0))
        paragraph.space_after = Pt(item.get("after", 2))
        run = paragraph.add_run()
        run.text = item.get("text", "")
        style_run(
            run,
            item.get("size", 14),
            item.get("bold", False),
            item.get("color", INK),
        )
    return frame_box


def fill_shape(shape_obj, lines, align="left", anchor="top"):
    tf = shape_obj.text_frame
    tf.word_wrap = True
    tf.auto_size = None
    tf.margin_left = Inches(0.16)
    tf.margin_right = Inches(0.14)
    tf.margin_top = Inches(0.12)
    tf.margin_bottom = Inches(0.08)
    tf.vertical_anchor = {
        "top": MSO_ANCHOR.TOP,
        "middle": MSO_ANCHOR.MIDDLE,
    }[anchor]
    align_map = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER}
    for index, item in enumerate(lines):
        paragraph = tf.paragraphs[0] if index == 0 else tf.add_paragraph()
        paragraph.alignment = align_map[item.get("align", align)]
        paragraph.space_before = Pt(item.get("before", 0))
        paragraph.space_after = Pt(item.get("after", 3))
        run = paragraph.add_run()
        run.text = item["text"]
        style_run(run, item.get("size", 14), item.get("bold", False), item.get("color", INK))
    return shape_obj


def content_slide(prs, section, title):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, prs.slide_height)
    bg.fill.solid()
    bg.fill.fore_color.rgb = rgb(BG)
    bg.line.fill.background()
    bg.shadow.inherit = False
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, Inches(0.08))
    bar.fill.solid()
    bar.fill.fore_color.rgb = rgb(BLUE)
    bar.line.fill.background()
    bar.shadow.inherit = False
    text(slide, 0.42, 0.2, 10, 0.28, [{"text": section, "size": 12, "bold": True, "color": TEAL}])
    text(slide, 0.42, 0.46, 12.4, 0.48, [{"text": title, "size": 26, "bold": True, "color": NAVY}])
    return slide


def footer(slide, page, total):
    text(
        slide,
        0.42,
        7.12,
        8,
        0.28,
        [{"text": "SONiC 中的 LAG / LACP", "size": 11, "color": MUTED}],
    )
    text(
        slide,
        10.4,
        7.12,
        2.5,
        0.28,
        [{"text": f"{page}  /  {total}", "size": 11, "color": MUTED, "align": "right"}],
        align="right",
    )


def notes(slide, body):
    slide.notes_slide.notes_text_frame.text = body


def build():
    prs = Presentation()
    prs.slide_width = Inches(W)
    prs.slide_height = Inches(H)
    prs.core_properties.title = "SONiC 中的 LAG / LACP"
    prs.core_properties.subject = "应用场景、使用方法、实现方式"
    blank = prs.slide_layouts[6]

    # 1 cover
    slide = prs.slides.add_slide(blank)
    cover = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, prs.slide_height)
    cover.fill.solid()
    cover.fill.fore_color.rgb = rgb(NAVY)
    cover.line.fill.background()
    cover.shadow.inherit = False
    box(slide, 0, 0, 0.16, H, TEAL, MSO_SHAPE.RECTANGLE, line=None)
    text(
        slide,
        0.7,
        1.55,
        11.5,
        0.36,
        [{"text": "技术介绍", "size": 16, "bold": True, "color": "7EE0C6"}],
    )
    text(
        slide,
        0.7,
        2.05,
        11.8,
        1.3,
        [{"text": "SONiC 中的 LAG / LACP", "size": 44, "bold": True, "color": WHITE}],
    )
    text(
        slide,
        0.7,
        3.45,
        10.5,
        0.9,
        [
            {
                "text": "应用场景、使用方法、实现方式",
                "size": 22,
                "color": "D6E2F0",
            }
        ],
    )
    text(
        slide,
        0.7,
        4.55,
        10.8,
        0.8,
        [
            {
                "text": "多条物理链路收成一条 PortChannel。LACP 在用户态 teamd 里协商，SONiC 再把结果同步到 SAI。",
                "size": 16,
                "color": "B7C7DA",
            }
        ],
    )
    pills = [("应用场景", TEAL), ("使用方法", BLUE), ("WSL 实验", "3D6BFF"), ("实现方式", "C47B12")]
    x = 0.7
    for label, color in pills:
        box(slide, x, 5.85, 1.85, 0.42, color, radius=0.5)
        text(
            slide,
            x,
            5.9,
            1.85,
            0.34,
            [{"text": label, "size": 14, "bold": True, "color": WHITE, "align": "center"}],
            align="center",
            margin=0,
        )
        x += 2.05
    notes(slide, "开场：LAG 是把多条链路捆成一条逻辑口。SONiC 里叫 PortChannel。这份材料按场景、用法、实现三部分讲。")

    # 2 toc
    slide = content_slide(prs, "目录", "这份材料讲四件事")
    cards = [
        ("01", "应用场景", TEAL, "什么时候把多条链路捆成一条 PortChannel。"),
        ("02", "使用方法", BLUE, "CONFIG_DB 里写什么，怎样确认协商成功、怎样看流量。"),
        ("03", "WSL 实验", "0E7C66", "这台机器上的两套拓扑和配置：netns 对打，以及 docker-sonic-vs。"),
        ("04", "实现方式", AMBER, "teammgrd、teamd、teamsyncd 的结构，以及它们交换的消息。"),
    ]
    for i, (num, title, color, body) in enumerate(cards):
        top = 1.28 + i * 1.4
        box(slide, 0.5, top, 12.3, 1.26, WHITE, radius=0.06)
        box(slide, 0.5, top, 0.1, 1.26, color, MSO_SHAPE.RECTANGLE)
        text(slide, 0.85, top + 0.28, 1.15, 0.6, [{"text": num, "size": 24, "bold": True, "color": color}])
        text(slide, 2.15, top + 0.16, 10.2, 0.42, [{"text": title, "size": 20, "bold": True, "color": NAVY}])
        text(slide, 2.15, top + 0.64, 10.2, 0.45, [{"text": body, "size": 15, "color": MUTED}])
    notes(slide, "实验 A 已经在这台 WSL 上跑通。实验 B 的镜像已载入，容器还没有拉起。")

    # 3 what
    slide = content_slide(prs, "应用场景", "LAG 把多条物理链路收成一条逻辑链路")
    points = [
        ("名字", "SONiC 里这条逻辑链路叫 PortChannel。对端看到的是一个聚合口。"),
        ("成员", "Ethernet 口加入之后不再单独承担这条业务，转发从聚合口进出。"),
        ("协议", "动态聚合用 LACP（IEEE 802.1AX）交换 LACPDU，双方确认哪些成员可以转发。"),
    ]
    for i, (title, body) in enumerate(points):
        left = 0.45 + i * 4.2
        card = box(slide, left, 1.4, 4.0, 2.15, WHITE, radius=0.08)
        fill_shape(
            card,
            [
                {"text": title, "size": 18, "bold": True, "color": NAVY, "after": 8},
                {"text": body, "size": 14, "color": INK},
            ],
        )
    box(slide, 0.45, 3.8, 12.4, 2.95, WHITE, radius=0.08)
    nodes = [
        (0.75, "服务器", SOFT_TEAL, TEAL),
        (4.55, "两条成员链路", SOFT_BLUE, BLUE),
        (8.55, "PortChannel", SOFT_AMBER, AMBER),
    ]
    for left, label, bg, color in nodes:
        box(slide, left, 4.55, 3.3, 1.15, bg, radius=0.1, line=color)
        text(
            slide,
            left,
            4.85,
            3.3,
            0.55,
            [{"text": label, "size": 18, "bold": True, "color": color, "align": "center"}],
            align="center",
            margin=0,
        )
    for left in (4.15, 8.0):
        box(slide, left, 4.95, 0.32, 0.28, BLUE, MSO_SHAPE.RIGHT_ARROW, radius=0.2)
    text(
        slide,
        0.7,
        5.9,
        12.0,
        0.5,
        [{"text": "成员口是物理链路。PortChannel 是它们对外的那一个接口。", "size": 14, "color": MUTED, "align": "center"}],
        align="center",
    )
    notes(slide, "强调名字：用户配置和 show 命令里都叫 PortChannel。LACP 是让双方同意成员集合的协议。")

    # 4 why
    slide = content_slide(prs, "应用场景", "它同时解决带宽、冗余和逐流稳定")
    why = [
        (TEAL, "带宽", "多条链路的容量叠在一起。不同的流被哈希到不同成员，聚合口的吞吐高于任意一条单链路。"),
        (BLUE, "冗余", "一条成员断开后，其余成员继续转发。min_links 规定至少几条成员活跃，聚合口才算可用。"),
        (AMBER, "逐流稳定", "同一条流始终走同一条成员，避免一条 TCP 连接的报文在多条链路上交叉导致乱序。"),
    ]
    for i, (color, title, body) in enumerate(why):
        top = 1.4 + i * 1.75
        box(slide, 0.5, top, 12.3, 1.58, WHITE, radius=0.08)
        box(slide, 0.74, top + 0.4, 0.16, 0.78, color, MSO_SHAPE.RECTANGLE)
        text(slide, 1.15, top + 0.22, 11.2, 0.42, [{"text": title, "size": 20, "bold": True, "color": NAVY}])
        text(slide, 1.15, top + 0.72, 11.2, 0.65, [{"text": body, "size": 15, "color": INK}])
    notes(slide, "后面验流量时会看到：一条 ping 只打中一个成员。要观察分担，需要多条不同的流。")

    # 5 scenes
    slide = content_slide(prs, "应用场景", "常见的三类接法")
    scenes = [
        ("服务器双上联", "主机两条线接到交换机的同一个 PortChannel。带宽叠加，单线拔掉业务还在。"),
        ("交换机互联", "两台交换机之间用两条或多条链路做 PortChannel，当作上行或横向带宽。"),
        ("接入侧多链路", "接入设备的多条链路绑进同一个聚合口，下游仍然只面对一个逻辑接口。"),
    ]
    for i, (title, body) in enumerate(scenes):
        left = 0.45 + i * 4.2
        card = box(slide, left, 1.45, 4.0, 3.15, WHITE, radius=0.08)
        fill_shape(
            card,
            [
                {"text": f"0{i+1}", "size": 14, "bold": True, "color": TEAL, "after": 6},
                {"text": title, "size": 20, "bold": True, "color": NAVY, "after": 10},
                {"text": body, "size": 15, "color": INK},
            ],
        )
    box(slide, 0.45, 4.85, 12.4, 1.95, WHITE, radius=0.08)
    text(
        slide,
        0.7,
        5.1,
        11.9,
        1.5,
        [
            {"text": "这次材料的范围是单机箱 PortChannel", "size": 18, "bold": True, "color": NAVY, "after": 6},
            {"text": "跨两台机箱的聚合由 mclagd 和 ICCP 处理，配置和状态机都是另一条路径。", "size": 15, "color": INK},
        ],
    )
    notes(slide, "如果听众问 MCLAG，说明它不走这条 teammgrd 路径，点到为止。")

    # 6 modes
    slide = content_slide(prs, "使用方法", "动态 LACP 是 SONiC 的默认路径")
    left = box(slide, 0.45, 1.4, 6.15, 5.4, WHITE, radius=0.08)
    fill_shape(
        left,
        [
            {"text": "动态 LACP", "size": 22, "bold": True, "color": BLUE, "after": 8},
            {"text": "当前 master 的 teammgrd 创建聚合口时，runner 固定写成 lacp。", "size": 15, "color": INK, "after": 10},
            {"text": "双方交换 LACPDU。成员变成 selected、state 为 current 之后才转发。", "size": 15, "color": INK, "after": 10},
            {"text": "可配 min_links、fast_rate、fallback、lacp_key。", "size": 15, "color": INK, "after": 10},
            {"text": "这次实验 A 和实验 B 走的都是这条路径。", "size": 15, "bold": True, "color": NAVY},
        ],
    )
    right = box(slide, 6.8, 1.4, 6.05, 5.4, WHITE, radius=0.08)
    fill_shape(
        right,
        [
            {"text": "静态捆绑", "size": 22, "bold": True, "color": AMBER, "after": 8},
            {"text": "成员链路 up 就参与转发，中间不交换 LACPDU。", "size": 15, "color": INK, "after": 10},
            {"text": "libteam 侧使用 loadbalance。部分 SONiC 版本的 static 标志会走这条路径，也有版本改成 roundrobin。", "size": 15, "color": INK, "after": 10},
            {"text": "适合对端没有 LACP 的设备，例如一部分 PXE 启动环境。", "size": 15, "color": INK, "after": 10},
            {"text": "当前 master 的 addLag() 没有这条分支。", "size": 15, "bold": True, "color": NAVY},
        ],
    )
    notes(slide, "静态模式按 libteam 和历史 PR 来讲。2026-11 核对的 master teammgr.cpp 里 addLag 只生成 lacp runner。")

    # 7 config
    slide = content_slide(prs, "使用方法", "配置写进 CONFIG_DB，由 teammgrd 拉起 teamd")
    text(
        slide,
        0.5,
        1.25,
        12.3,
        0.4,
        [{"text": "config portchannel add    →    CONFIG_DB  PORTCHANNEL / PORTCHANNEL_MEMBER    →    teammgrd", "size": 15, "bold": True, "color": NAVY}],
    )
    rows = [
        ("admin_status", "管理状态。up 之后 team 设备才能正常工作。"),
        ("mtu", "默认 9100。创建完成后再设到聚合口上。"),
        ("min_links", "最少活跃成员数，默认 1。传给 teamd 时字段名是 min_ports。"),
        ("fast_rate", "置上本端 LACP 短超时位。发送周期要等对端也广告 fast，才从 30 秒改到 1 秒。"),
        ("fallback", "对端暂时没有 LACP 时，允许退回单口转发。"),
        ("lacp_key", "同一聚合口的成员必须使用同一把 key。默认 auto。"),
    ]
    for i, (name, desc) in enumerate(rows):
        col = i % 2
        row = i // 2
        left = 0.45 + col * 6.4
        top = 1.85 + row * 1.6
        card = box(slide, left, top, 6.15, 1.45, WHITE, radius=0.08)
        fill_shape(
            card,
            [
                {"text": name, "size": 16, "bold": True, "color": BLUE, "after": 4},
                {"text": desc, "size": 14, "color": INK},
            ],
        )
    notes(slide, "CLI 默认写入 admin_status=up、mtu=9100、lacp_key=auto、min_links=1。fast_rate 和 fallback 按需加。")

    # 8 key
    slide = content_slide(prs, "使用方法", "lacp_key=auto 会在数字前加一个 1")
    text(
        slide,
        0.5,
        1.28,
        12.3,
        0.7,
        [
            {
                "text": "取名字里从第一位数字开始的子串，前面再加 1。前导零保留，所以 10 和 010 不会变成同一把 key。",
                "size": 16,
                "color": INK,
            }
        ],
    )
    samples = [
        ("PortChannel0001", "10001"),
        ("PortChannel10", "110"),
        ("PortChannel010", "1010"),
    ]
    for i, (name, key) in enumerate(samples):
        left = 0.45 + i * 4.2
        box(slide, left, 2.25, 4.0, 2.35, WHITE, radius=0.08)
        text(slide, left + 0.2, 2.45, 3.6, 0.4, [{"text": name, "size": 16, "bold": True, "color": NAVY}])
        text(slide, left + 0.2, 2.95, 3.6, 0.35, [{"text": "auto", "size": 13, "color": MUTED}])
        text(slide, left + 0.2, 3.35, 3.6, 0.8, [{"text": key, "size": 32, "bold": True, "color": BLUE}])
    box(slide, 0.45, 4.85, 12.4, 1.95, WHITE, radius=0.08)
    text(
        slide,
        0.7,
        5.1,
        11.9,
        1.5,
        [
            {"text": "key 在本端内部比较", "size": 18, "bold": True, "color": NAVY, "after": 6},
            {"text": "同一台设备上要进同一个 PortChannel 的成员使用同一把 key。对端可以用另一把。实验 A 里 sw 侧手工写成 1001，peer 侧写成 1，协商仍然能够完成。", "size": 15, "color": INK},
        ],
    )
    notes(slide, "代码在 teammgr.cpp generateLacpKey：stoul(\"1\" + 名字里从第一位数字起的子串)。空字符串按 0，兼容旧配置。")

    # 9 lab A
    slide = content_slide(prs, "使用方法", "实验 A：两个 netns 对打，只看 LACP")
    steps = [
        ("1", "成员先 down", "内核拒绝把已经 up 的口收进 team。"),
        ("2", "启动 teamd", "两边各一个进程，runner 用 lacp。"),
        ("3", "team 设备先 up", "设备 down 时 LACPDU 发不出去。"),
        ("4", "teamdctl port add", "先写入 lacp_key 和 ethtool link watch，再加入成员。"),
    ]
    for i, (num, title, body) in enumerate(steps):
        left = 0.4 + i * 3.22
        card = box(slide, left, 1.4, 3.05, 2.7, WHITE, radius=0.08)
        fill_shape(
            card,
            [
                {"text": num, "size": 20, "bold": True, "color": BLUE, "after": 4},
                {"text": title, "size": 16, "bold": True, "color": NAVY, "after": 8},
                {"text": body, "size": 13, "color": INK},
            ],
        )
    box(slide, 0.4, 4.35, 12.5, 2.45, WHITE, radius=0.08)
    text(
        slide,
        0.65,
        4.55,
        12.0,
        2.05,
        [
            {"text": "怎样算协商成功", "size": 16, "bold": True, "color": NAVY, "after": 6},
            {"text": "teamdctl state view 里两个成员都是 selected: yes，state: current，fast rate: yes。", "size": 15, "color": INK, "after": 4},
            {"text": "以 root 启动时会打印 This program is not intended to be run as root. 进程继续运行。SONiC 里的 teamd 也会打出这一行。", "size": 15, "color": INK},
        ],
    )
    notes(slide, "拓扑是 sw 的 PortChannel0001 对 peer 的 pc0，中间两条 veth。命令在 docs/lag-lab.md 第 4 节。")
    add_lab_a_topology(prs)
    add_lab_a_config(prs)

    # 10 traffic
    slide = content_slide(prs, "使用方法", "地址写在聚合口上，用多条流看分担")
    cards = [
        (TEAL, "地址放哪", "IPv4 或 IPv6 配在 PortChannel / team 设备上。成员口不配业务地址。"),
        (BLUE, "一条流", "一次 ping 是一条流，哈希结果固定，计数只会涨在其中一个成员上。"),
        (AMBER, "多条流", "变换 UDP 目的端口可以打出多条流，两条成员的发送计数都会上涨。"),
    ]
    for i, (color, title, body) in enumerate(cards):
        left = 0.45 + i * 4.2
        card = box(slide, left, 1.45, 4.0, 2.7, WHITE, radius=0.08)
        fill_shape(
            card,
            [
                {"text": title, "size": 18, "bold": True, "color": color, "after": 8},
                {"text": body, "size": 15, "color": INK},
            ],
        )
    box(slide, 0.45, 4.4, 12.4, 2.4, WHITE, radius=0.08)
    text(
        slide,
        0.7,
        4.65,
        11.9,
        1.95,
        [
            {"text": "两套哈希", "size": 18, "bold": True, "color": NAVY, "after": 6},
            {"text": "从这台 Linux 自己发出的流量，由内核 team 设备做哈希。", "size": 15, "color": INK, "after": 4},
            {"text": "报文已经进入交换芯片之后，转发用的是 SAI 里的 LAG 哈希。实验 A 只能看到前一种。", "size": 15, "color": INK},
        ],
    )
    notes(slide, "计数命令是 ip -s link。不要因为单条 ping 只走一个口就判断聚合失败。")

    # 11 lab B
    slide = content_slide(prs, "使用方法", "实验 B：在 docker-sonic-vs 里看到整条控制面")
    dbs = [
        ("4", "CONFIG_DB", "PORTCHANNEL|", "PortChannel0001", "分隔符是竖线"),
        ("0", "APPL_DB", "LAG_TABLE:", "PortChannel0001", "分隔符是冒号"),
        ("6", "STATE_DB", "LAG_TABLE|", "PortChannel0001", "分隔符是竖线"),
        ("1", "ASIC_DB", "SAI_OBJECT_TYPE_LAG", "", "软件 SAI"),
    ]
    for i, (num, name, key1, key2, sep) in enumerate(dbs):
        left = 0.4 + i * 3.22
        card = box(slide, left, 1.4, 3.05, 2.55, WHITE, radius=0.08)
        lines = [
            {"text": f"库 {num}", "size": 13, "bold": True, "color": TEAL, "after": 2},
            {"text": name, "size": 18, "bold": True, "color": NAVY, "after": 6},
            {"text": key1, "size": 13, "color": INK, "after": 0 if key2 else 4},
        ]
        if key2:
            lines.append({"text": key2, "size": 13, "color": INK, "after": 4})
        lines.append({"text": sep, "size": 13, "color": MUTED})
        fill_shape(card, lines)
    box(slide, 0.4, 4.2, 12.5, 2.6, WHITE, radius=0.08)
    text(
        slide,
        0.65,
        4.4,
        12.0,
        2.2,
        [
            {"text": "在容器里可以继续做的事", "size": 16, "bold": True, "color": NAVY, "after": 6},
            {"text": "config portchannel add，再 member add。show interfaces portchannel 里 S 表示 selected，D 表示 deselected。", "size": 15, "color": INK, "after": 4},
            {"text": "redis-cli 连不上 TCP 时，改用 -s /var/run/redis/redis.sock。teamsyncd 和 orchagent 只存在于这个镜像里。", "size": 15, "color": INK, "after": 4},
            {"text": "实验 A 的 netns 和实验 B 的容器都叫 sw，两套要分开跑。", "size": 15, "bold": True, "color": AMBER},
        ],
    )
    notes(slide, "VS 镜像已经加载为 docker-sonic-vs:latest。启动步骤在 docs/lag-lab.md 第 6 节。ASIC_DB 能看见对象，是因为 VS 用的是软件 SAI。")
    add_lab_b_topology(prs)

    # 12 flow
    slide = content_slide(prs, "实现方式", "一条配置从 CLI 走到 SAI")
    text(slide, 0.45, 1.22, 4, 0.32, [{"text": "配置下发", "size": 14, "bold": True, "color": BLUE}])
    down = [
        ("CLI", "config portchannel"),
        ("CONFIG_DB", "PORTCHANNEL"),
        ("teammgrd", "每个 LAG 一个进程"),
        ("teamd", "LACP 状态机"),
        ("内核 team", "loadbalance"),
    ]
    _flow_row(slide, down, 1.58, BLUE, SOFT_BLUE)
    text(slide, 0.45, 3.85, 4, 0.32, [{"text": "状态同步", "size": 14, "bold": True, "color": TEAL}])
    up = [
        ("netlink", "链路变化"),
        ("teamsyncd", "成员能否转发"),
        ("APPL / STATE", "Redis"),
        ("PortsOrch", "create_lag"),
        ("SAI", "ASIC_DB"),
    ]
    _flow_row(slide, up, 4.22, TEAL, SOFT_TEAL)
    text(
        slide,
        0.45,
        6.45,
        12.4,
        0.45,
        [{"text": "VS 上的 SAI 是软件实现，所以没有真实芯片也能在 ASIC_DB 里看到 LAG 对象。", "size": 14, "color": MUTED}],
    )
    notes(slide, "上排是配置往下走，下排是状态往 ASIC 走。中间的内核 team 设备是两排的交汇点。")

    add_teammgr_arch(prs)

    # 13 control
    slide = content_slide(prs, "实现方式", "teammgrd 负责把配置变成一个 teamd")
    items = [
        ("读表", "doLagTask 处理 CONFIG_DB 里 PORTCHANNEL 的增删改。"),
        ("拉起进程", "addLag 执行 teamd -t <名字> -c <JSON>。每个 PortChannel 一个 teamd。"),
        ("加入成员", "addLagMember 先把成员 down，再 teamdctl 写入 lacp_key 和 ethtool，然后 port add。"),
        ("收尾", "删除聚合口时对对应 teamd 发 SIGTERM。"),
    ]
    for i, (title, body) in enumerate(items):
        col = i % 2
        row = i // 2
        left = 0.45 + col * 6.4
        top = 1.4 + row * 2.15
        card = box(slide, left, top, 6.15, 2.0, WHITE, radius=0.08)
        fill_shape(
            card,
            [
                {"text": title, "size": 18, "bold": True, "color": NAVY, "after": 6},
                {"text": body, "size": 15, "color": INK},
            ],
        )
    text(
        slide,
        0.5,
        5.85,
        12.3,
        1.05,
        [
            {"text": "代码在 sonic-swss 的 cfgmgr/teammgr.cpp：addLag、addLagMember、generateLacpKey。", "size": 14, "color": MUTED, "after": 2},
            {"text": "成员如果正被别的进程拉起，port add 会失败并返回 task_need_retry，下一轮再试。", "size": 14, "color": MUTED},
        ],
    )
    notes(slide, "addLag 的 JSON 里 runner.name 是 lacp，active 为 true，并按配置附上 min_ports、fallback、fast_rate。")

    add_teamd_arch(prs)

    # 14 protocol
    slide = content_slide(prs, "实现方式", "LACP 状态机在用户态，内核只负责捆绑和哈希")
    left = box(slide, 0.45, 1.4, 6.15, 5.4, WHITE, radius=0.08)
    fill_shape(
        left,
        [
            {"text": "用户态 teamd", "size": 20, "bold": True, "color": BLUE, "after": 8},
            {"text": "LACP 的周期发送、超时和 selected 判断都在 libteam 的 teamd 里。", "size": 15, "color": INK, "after": 8},
            {"text": "team 设备 admin down 时，lacpdu_send() 直接返回，报文不会出门。", "size": 15, "color": INK, "after": 8},
            {"text": "初始周期是 30 秒。对端广告短超时之后，周期改成 1 秒。", "size": 15, "color": INK, "after": 8},
            {"text": "fast_rate 置的是本端超时位，它自己不会立刻把周期改短。", "size": 15, "color": INK},
        ],
    )
    right = box(slide, 6.8, 1.4, 6.05, 5.4, WHITE, radius=0.08)
    fill_shape(
        right,
        [
            {"text": "内核 team", "size": 20, "bold": True, "color": TEAL, "after": 8},
            {"text": "模式有 broadcast、roundrobin、random、activebackup、loadbalance。", "size": 15, "color": INK, "after": 8},
            {"text": "LACP runner 底下使用的是 loadbalance。", "size": 15, "color": INK, "after": 8},
            {"text": "内核配置里对应的是 CONFIG_NET_TEAM 和 CONFIG_NET_TEAM_MODE_LOADBALANCE。", "size": 15, "color": INK, "after": 8},
            {"text": "默认 WSL 内核没有 team 驱动，所以实验前换成了带 team 的内核。", "size": 15, "color": INK},
        ],
    )
    notes(slide, "不要在内核 config 里找 CONFIG_NET_TEAM_MODE_LACP，这个符号不存在。")

    add_teamsync_arch(prs)

    # 15 sync
    slide = content_slide(prs, "实现方式", "teamsyncd 报状态，PortsOrch 写成 SAI 对象")
    steps = [
        ("1", "teamsyncd", "收 netlink 的 RTM_NEWLINK / RTM_DELLINK，再用 libteam 看每个成员。"),
        ("2", "写 Redis", "成员可以转发时，APPL_DB 的 LAG_MEMBER_TABLE 记为 enabled，并更新 STATE_DB 的 LAG_TABLE。"),
        ("3", "PortsOrch", "在 portsorch.cpp 里处理 LAG。调用 SAI create_lag 和 create_lag_member。"),
        ("4", "未选中成员", "把该成员的 ingress disable 和 egress disable 置上，芯片不再从它收发。"),
    ]
    for i, (num, title, body) in enumerate(steps):
        top = 1.35 + i * 1.35
        box(slide, 0.45, top, 12.4, 1.22, WHITE, radius=0.08)
        text(slide, 0.65, top + 0.32, 0.6, 0.5, [{"text": num, "size": 20, "bold": True, "color": BLUE}])
        text(slide, 1.4, top + 0.16, 3.2, 0.85, [{"text": title, "size": 16, "bold": True, "color": NAVY}], anchor="middle")
        text(slide, 4.6, top + 0.22, 7.9, 0.8, [{"text": body, "size": 14, "color": INK}])
    notes(slide, "当前 master 没有单独的 lagorch.cpp，LAG 的 SAI 调用在 PortsOrch。代码文件是 teamsyncd/teamsync.cpp 和 orchagent/portsorch.cpp。")

    add_interaction(prs)
    add_messages(prs)

    # 16 close
    slide = content_slide(prs, "收尾", "使用时先记住这三件事")
    rules = [
        ("1", "成员先 down 再加入", "口还是 up 的时候，内核会拒绝把它收进 team，teamdctl 返回 PortAddFail。"),
        ("2", "team 设备先 up", "设备 down 时第一批 LACPDU 被丢掉，状态会停在 defaulted，要等下一个周期。"),
        ("3", "地址写在 PortChannel 上", "业务地址和路由都放在聚合口。成员口只负责被选中和转发。"),
    ]
    for i, (num, title, body) in enumerate(rules):
        top = 1.35 + i * 1.45
        box(slide, 0.45, top, 8.3, 1.32, WHITE, radius=0.08)
        text(slide, 0.65, top + 0.35, 0.55, 0.5, [{"text": num, "size": 22, "bold": True, "color": BLUE}])
        text(slide, 1.35, top + 0.16, 7.1, 0.4, [{"text": title, "size": 16, "bold": True, "color": NAVY}])
        text(slide, 1.35, top + 0.58, 7.1, 0.58, [{"text": body, "size": 13, "color": INK}])
    box(slide, 8.95, 1.35, 3.9, 4.22, NAVY, radius=0.08)
    text(
        slide,
        9.15,
        1.6,
        3.5,
        3.7,
        [
            {"text": "两套实验", "size": 16, "bold": True, "color": WHITE, "after": 10},
            {"text": "A  本机 teamd", "size": 14, "bold": True, "color": "7EE0C6", "after": 2},
            {"text": "能看协商和计数", "size": 13, "color": "D6E2F0", "after": 10},
            {"text": "B  docker-sonic-vs", "size": 14, "bold": True, "color": "7EE0C6", "after": 2},
            {"text": "能看 CLI、Redis、teamsyncd、orchagent", "size": 13, "color": "D6E2F0", "after": 12},
            {"text": "手册", "size": 13, "bold": True, "color": WHITE, "after": 2},
            {"text": "docs/lag-lab.md", "size": 13, "color": "D6E2F0"},
        ],
    )
    notes(slide, "结束时把听众带回手册。两套实验不要同时开，因为都占用 sw 这个名字。")

    total = len(prs.slides)
    for index, slide in enumerate(prs.slides, start=1):
        if index == 1:
            continue
        footer(slide, index, total)

    prs.save(OUT)
    print(f"WROTE {OUT} slides={total}")


def _flow_row(slide, items, top, color, bg):
    count = len(items)
    left0 = 0.4
    gap = 0.28
    width = (12.55 - gap * (count - 1)) / count
    for i, (title, sub) in enumerate(items):
        left = left0 + i * (width + gap)
        box(slide, left, top, width, 1.85, bg, radius=0.1, line=color)
        text(slide, left + 0.08, top + 0.35, width - 0.16, 0.55, [{"text": title, "size": 15, "bold": True, "color": NAVY, "align": "center"}], align="center", margin=0)
        text(slide, left + 0.08, top + 0.95, width - 0.16, 0.55, [{"text": sub, "size": 12, "color": MUTED, "align": "center"}], align="center", margin=0)
        if i < count - 1:
            box(slide, left + width + 0.04, top + 0.78, 0.2, 0.22, color, MSO_SHAPE.RIGHT_ARROW)


def _side(slide, left, top, width, height, title, color, items):
    box(slide, left, top, width, height, WHITE, radius=0.08)
    text(slide, left + 0.15, top + 0.12, width - 0.3, 0.36, [{"text": title, "size": 16, "bold": True, "color": color}])
    inner_top = top + 0.55
    inner_h = (height - 0.75) / len(items)
    for head, body in items:
        card = box(slide, left + 0.18, inner_top + 0.04, width - 0.36, inner_h - 0.1, "F8FAFC", radius=0.08)
        fill_shape(
            card,
            [
                {"text": head, "size": 14, "bold": True, "color": NAVY, "after": 2},
                {"text": body, "size": 12, "color": INK},
            ],
        )
        inner_top += inner_h


def add_lab_a_topology(prs):
    slide = content_slide(prs, "WSL 实验", "实验 A 的拓扑：两个命名空间对打")
    text(
        slide,
        0.4,
        1.18,
        12.5,
        0.32,
        [{"text": "这套已经在本机跑通。两边成员都是 selected: yes，state: current。", "size": 14, "color": TEAL}],
    )
    box(slide, 0.35, 1.6, 5.7, 5.2, WHITE, radius=0.08)
    box(slide, 7.28, 1.6, 5.7, 5.2, WHITE, radius=0.08)
    text(slide, 0.55, 1.75, 5.3, 0.38, [{"text": "netns sw", "size": 18, "bold": True, "color": BLUE}])
    text(slide, 7.48, 1.75, 5.3, 0.38, [{"text": "netns peer", "size": 18, "bold": True, "color": TEAL}])
    box(slide, 0.6, 2.25, 5.2, 0.8, SOFT_BLUE, radius=0.1, line=BLUE)
    text(slide, 0.6, 2.42, 5.2, 0.48, [{"text": "PortChannel0001", "size": 18, "bold": True, "color": NAVY, "align": "center"}], align="center", margin=0)
    box(slide, 7.53, 2.25, 5.2, 0.8, SOFT_TEAL, radius=0.1, line=TEAL)
    text(slide, 7.53, 2.42, 5.2, 0.48, [{"text": "pc0", "size": 18, "bold": True, "color": NAVY, "align": "center"}], align="center", margin=0)
    pairs = (("sw-eth0", "peer-eth0"), ("sw-eth1", "peer-eth1"))
    for index, (left_name, right_name) in enumerate(pairs):
        top = 3.3 + index * 1.55
        box(slide, 0.6, top, 5.2, 1.35, SOFT_BLUE, radius=0.08, line=BLUE)
        text(slide, 0.78, top + 0.22, 4.85, 0.38, [{"text": left_name, "size": 16, "bold": True, "color": NAVY}])
        text(slide, 0.78, top + 0.68, 4.85, 0.4, [{"text": "lacp_key 1001 · ethtool", "size": 13, "color": MUTED}])
        box(slide, 7.53, top, 5.2, 1.35, SOFT_TEAL, radius=0.08, line=TEAL)
        text(slide, 7.7, top + 0.22, 4.85, 0.38, [{"text": right_name, "size": 16, "bold": True, "color": NAVY}])
        text(slide, 7.7, top + 0.68, 4.85, 0.4, [{"text": "lacp_key 1 · ethtool", "size": 13, "color": MUTED}])
        text(
            slide,
            6.05,
            top + 0.28,
            1.22,
            0.75,
            [
                {"text": "veth", "size": 13, "bold": True, "color": BLUE, "align": "center"},
                {"text": "LACPDU", "size": 11, "color": MUTED, "align": "center"},
            ],
            align="center",
            margin=0,
        )
    notes(slide, "两条 veth 分别是 sw-eth0/peer-eth0 和 sw-eth1/peer-eth1。地址如果要测流量，写在 PortChannel0001 和 pc0 上。")


def add_lab_a_config(prs):
    slide = content_slide(prs, "WSL 实验", "实验 A 的配置")
    left = box(slide, 0.4, 1.28, 6.2, 3.7, WHITE, radius=0.08)
    fill_shape(
        left,
        [
            {"text": "sw    /root/pc-sw.json", "size": 16, "bold": True, "color": BLUE, "after": 6},
            {"text": "device: PortChannel0001", "size": 14, "color": INK, "after": 2},
            {"text": "runner: lacp，active，fast_rate", "size": 14, "color": INK, "after": 2},
            {"text": "min_ports: 1", "size": 14, "color": INK, "after": 8},
            {"text": "成员 sw-eth0、sw-eth1", "size": 14, "bold": True, "color": NAVY, "after": 2},
            {"text": "lacp_key 1001，link_watch 为 ethtool", "size": 14, "color": INK},
        ],
    )
    right = box(slide, 6.8, 1.28, 6.1, 3.7, WHITE, radius=0.08)
    fill_shape(
        right,
        [
            {"text": "peer    /root/pc-peer.json", "size": 16, "bold": True, "color": TEAL, "after": 6},
            {"text": "device: pc0", "size": 14, "color": INK, "after": 2},
            {"text": "runner: lacp，active，fast_rate", "size": 14, "color": INK, "after": 2},
            {"text": "min_ports: 1", "size": 14, "color": INK, "after": 8},
            {"text": "成员 peer-eth0、peer-eth1", "size": 14, "bold": True, "color": NAVY, "after": 2},
            {"text": "lacp_key 1，link_watch 为 ethtool", "size": 14, "color": INK},
        ],
    )
    box(slide, 0.4, 5.15, 12.5, 1.7, WHITE, radius=0.08)
    text(
        slide,
        0.6,
        5.3,
        12.1,
        1.4,
        [
            {"text": "启动顺序", "size": 15, "bold": True, "color": NAVY, "after": 4},
            {"text": "1  成员口 down     2  teamd -d -t 名字 -f json     3  ip link set 聚合口 up", "size": 14, "color": INK, "after": 3},
            {"text": "4  teamdctl port config update，再 port add。完整命令在 docs/lag-lab.md 第 4 节。", "size": 14, "color": INK},
        ],
    )
    notes(slide, "1001 和 1 是实验里手工指定的 key。SONiC auto 给 PortChannel0001 算出的是 10001。")


def add_lab_b_topology(prs):
    slide = content_slide(prs, "WSL 实验", "实验 B 的拓扑：一台虚拟交换机，四台单臂服务器")
    text(
        slide,
        0.4,
        1.16,
        12.5,
        0.4,
        [{"text": "镜像 docker-sonic-vs:latest 已经载入。这次会话里 vs 容器还没有拉起，下面是按手册启动后的拓扑。", "size": 13, "color": AMBER}],
    )
    servers = (
        ("sw-srv0", "eth0", "eth1", "Ethernet0"),
        ("sw-srv1", "eth0", "eth2", "Ethernet4"),
        ("sw-srv2", "eth0", "eth3", "Ethernet8"),
        ("sw-srv3", "eth0", "eth4", "Ethernet12"),
    )
    for index, (name, left_if, right_if, sonic) in enumerate(servers):
        top = 1.68 + index * 1.22
        box(slide, 0.35, top, 2.7, 1.08, WHITE, radius=0.08)
        text(slide, 0.45, top + 0.14, 2.5, 0.36, [{"text": name, "size": 15, "bold": True, "color": NAVY}])
        text(slide, 0.45, top + 0.52, 2.5, 0.36, [{"text": left_if, "size": 13, "color": MUTED}])
        text(slide, 3.15, top + 0.32, 1.15, 0.4, [{"text": "veth", "size": 12, "bold": True, "color": BLUE, "align": "center"}], align="center", margin=0)
        text(slide, 4.2, top + 0.28, 2.3, 0.55, [{"text": f"{right_if}  →  {sonic}", "size": 13, "bold": True, "color": INK}])
    box(slide, 6.55, 1.68, 6.35, 4.88, WHITE, radius=0.08)
    text(
        slide,
        6.75,
        1.85,
        6.0,
        4.5,
        [
            {"text": "容器 sw 与 vs 共用网络", "size": 16, "bold": True, "color": NAVY, "after": 8},
            {"text": "sw 是 debian，只提供命名空间。", "size": 14, "color": INK, "after": 3},
            {"text": "vs 用 --network container:sw 跑 docker-sonic-vs。", "size": 14, "color": INK, "after": 10},
            {"text": "vs 里的进程", "size": 14, "bold": True, "color": BLUE, "after": 3},
            {"text": "teammgrd、teamd、teamsyncd、orchagent、redis", "size": 14, "color": INK, "after": 10},
            {"text": "Redis 套接字", "size": 14, "bold": True, "color": BLUE, "after": 3},
            {"text": "/var/run/redis-vs/sw 挂到容器里的 /var/run/redis", "size": 14, "color": INK, "after": 10},
            {"text": "配置", "size": 14, "bold": True, "color": BLUE, "after": 3},
            {"text": "config portchannel add PortChannel0001，成员 Ethernet0 和 Ethernet4。服务器上没有 LACP 时，成员显示 D。", "size": 14, "color": INK},
        ],
    )
    notes(slide, "create_vnet.sh -n 4 sw 会把交换机一侧的网卡改名为 eth1 到 eth4，SONiC 再映射成 Ethernet0/4/8/12。两套实验不能同时占用名字 sw。")


def add_teammgr_arch(prs):
    slide = content_slide(prs, "实现方式", "teammgrd 读配置，拉起 teamd")
    _side(
        slide,
        0.35,
        1.28,
        6.35,
        5.15,
        "进程内部",
        BLUE,
        [
            ("Select / Consumer", "订阅 CONFIG_DB 的 PORTCHANNEL 和 PORTCHANNEL_MEMBER。"),
            ("doLagTask → addLag", "每个 PortChannel 执行一次 teamd，runner 写成 lacp。"),
            ("doLagMemberTask", "addLagMember 先把成员 down，再通过 teamdctl 加入。"),
            ("删除", "对对应的 teamd 进程发送 SIGTERM。"),
        ],
    )
    _side(
        slide,
        6.85,
        1.28,
        6.1,
        5.15,
        "它发出的动作",
        TEAL,
        [
            ("启动 teamd", "teamd -d -t 名字 -c JSON，带上 min_ports、fast_rate、fallback。"),
            ("ip link", "成员 down；聚合口设置 admin_status 和 mtu。"),
            ("teamdctl", "port config update：lacp_key 和 ethtool，然后 port add。"),
            ("顺手写 Redis", "mtu、tpid、learn_mode、system_mac 写入 APPL_DB。system_mac 也写 STATE_DB。"),
        ],
    )
    text(slide, 0.4, 6.52, 12.5, 0.35, [{"text": "代码：sonic-swss cfgmgr/teammgr.cpp。真实设备上它和 teamd 同在 teamd 容器；VS 里所有进程在同一个容器。", "size": 12, "color": MUTED}])
    notes(slide, "成员能不能转发不是 teammgrd 写的。那个 status 来自 teamsyncd。")


def add_teamd_arch(prs):
    slide = content_slide(prs, "实现方式", "teamd：一个 PortChannel 一个进程")
    _side(
        slide,
        0.35,
        1.28,
        6.35,
        5.15,
        "进程内部",
        BLUE,
        [
            ("配置", "device、runner.name=lacp、active、fast_rate、min_ports。"),
            ("LACP 状态机", "周期发送、超时、selected。初始周期 30 秒，对端广告 fast 后改为 1 秒。"),
            ("link watch", "实验和 SONiC 都用 ethtool，看成员链路是否 up。"),
            ("teamdctl 服务", "Unix 套接字。teammgrd 用它加成员，teamsyncd 用它确认进程还在。"),
        ],
    )
    _side(
        slide,
        6.85,
        1.28,
        6.1,
        5.15,
        "它对外做的事",
        TEAL,
        [
            ("内核 netlink", "创建 team 设备，enslave 成员，模式设为 loadbalance。"),
            ("LACPDU", "从成员口发出，以太网类型 0x8809。聚合口 admin down 时直接不发。"),
            ("被 teammgrd 调用", "port config update 写入 lacp_key，随后 port add。"),
            ("被 teamsyncd 连接", "teamdctl usock 读一份配置，用来证明 teamd 已经起来。"),
        ],
    )
    text(slide, 0.4, 6.52, 12.5, 0.35, [{"text": "LACP 状态机在 libteam 里，不在 SONiC 仓库。内核只提供 team 设备和哈希。", "size": 12, "color": MUTED}])
    notes(slide, "实验 A 就是单独把这个进程跑在两个 netns 里，没有 teammgrd 和 teamsyncd。")


def add_teamsync_arch(prs):
    slide = content_slide(prs, "实现方式", "teamsyncd 把内核状态写成 Redis")
    _side(
        slide,
        0.35,
        1.28,
        6.35,
        5.15,
        "进程内部",
        BLUE,
        [
            ("NetLink onMsg", "只处理 RTM_NEWLINK 和 RTM_DELLINK，并且链路类型必须是 team。"),
            ("addLag / removeLag", "记录 admin、oper、mtu。DELLINK 时删掉 LAG 和它的成员。"),
            ("TeamPortSync", "每个 LAG 一个对象，监听端口变化和选项变化。"),
            ("探活", "teamdctl 连上该 LAG，读到配置才认为 teamd 可用，然后写 STATE_DB。"),
        ],
    )
    _side(
        slide,
        6.85,
        1.28,
        6.1,
        5.15,
        "它写出的键",
        TEAL,
        [
            ("APPL_DB LAG_TABLE:名字", "admin_status、oper_status、mtu、state=ok。分隔符是冒号。"),
            ("APPL_DB LAG_MEMBER_TABLE", "键是 名字:成员。status 为 enabled 或 disabled。"),
            ("STATE_DB LAG_TABLE|名字", "同一组 LAG 状态。分隔符是竖线。teamd 未就绪时先不写。"),
            ("谁来消费", "PortsOrch 订阅 APPL_DB，再调用 SAI create_lag 和 create_lag_member。"),
        ],
    )
    text(slide, 0.4, 6.52, 12.5, 0.35, [{"text": "代码：sonic-swss teamsyncd/teamsync.cpp。真实设备上它在 teamd 容器，和 teamd 在一起；orchagent 在 swss 容器。", "size": 12, "color": MUTED}])
    notes(slide, "enabled 来自 team_get_port_enabled。选不中的成员写成 disabled，PortsOrch 再把入向和出向关掉。")


def add_interaction(prs):
    slide = content_slide(prs, "实现方式", "从配置走到 SAI 的通道")
    row1 = (
        ("CONFIG_DB", "PORTCHANNEL\nMEMBER"),
        ("teammgrd", "读配置"),
        ("teamd", "LACP"),
        ("对端 teamd", "LACPDU"),
    )
    row2 = (
        ("内核 team", "loadbalance"),
        ("teamsyncd", "看 netlink"),
        ("APPL / STATE", "Redis"),
        ("PortsOrch", "SAI"),
    )
    captions1 = ("SET / DEL", "teamdctl", "LACPDU")
    captions2 = ("链路", "LAG 表", "SAI")
    _actor_row(slide, row1, captions1, 1.35, BLUE, SOFT_BLUE)
    text(
        slide,
        0.4,
        3.15,
        12.5,
        0.55,
        [{"text": "teamd 用 netlink 创建内核 team。teamsyncd 再用 teamdctl 连回 teamd，确认进程还在。", "size": 14, "color": NAVY, "align": "center"}],
        align="center",
    )
    _actor_row(slide, row2, captions2, 3.75, TEAL, SOFT_TEAL)
    box(slide, 0.4, 5.85, 12.5, 1.05, WHITE, radius=0.08)
    text(
        slide,
        0.55,
        6.0,
        12.2,
        0.75,
        [{"text": "teammgrd 另外还会 ip link set，并把 mtu、tpid、learn_mode、system_mac 写入 APPL_DB。成员的 enabled / disabled 只由 teamsyncd 写。", "size": 13, "color": INK}],
    )
    notes(slide, "下一页按时间顺序列出每条消息的名字。")


def _actor_row(slide, actors, captions, top, color, bg):
    width = 2.45
    gap = 0.72
    left0 = 0.4
    for index, (title, sub) in enumerate(actors):
        left = left0 + index * (width + gap)
        box(slide, left, top, width, 1.45, bg, radius=0.1, line=color)
        text(slide, left + 0.08, top + 0.28, width - 0.16, 0.45, [{"text": title, "size": 15, "bold": True, "color": NAVY, "align": "center"}], align="center", margin=0)
        text(slide, left + 0.08, top + 0.78, width - 0.16, 0.45, [{"text": sub.replace("\n", " "), "size": 12, "color": MUTED, "align": "center"}], align="center", margin=0)
        if index < len(captions):
            text(
                slide,
                left + width,
                top + 0.48,
                gap,
                0.45,
                [{"text": captions[index], "size": 11, "bold": True, "color": color, "align": "center"}],
                align="center",
                margin=0,
            )


def add_messages(prs):
    slide = content_slide(prs, "实现方式", "它们实际交换的消息")
    rows = [
        ("1", "CONFIG_DB → teammgrd", "PORTCHANNEL|名字 与 PORTCHANNEL_MEMBER|名字|成员，操作 SET 或 DEL"),
        ("2", "teammgrd → teamd", "执行 teamd -d -t 名字 -c JSON，runner 为 lacp"),
        ("3", "teammgrd → 内核", "ip link set 成员 down；再设置聚合口的 admin_status 和 mtu"),
        ("4", "teammgrd → teamdctl", "Unix 套接字：port config update（lacp_key、ethtool），然后 port add"),
        ("5", "teamd → 内核", "netlink：创建 team，enslave 成员，模式 loadbalance"),
        ("6", "teamd ↔ 对端", "成员链路上的 LACPDU，以太网类型 0x8809"),
        ("7", "内核 → teamsyncd", "RTM_NEWLINK / RTM_DELLINK，只接收类型为 team 的链路"),
        ("8", "teamsyncd → teamd", "libteam 事件；teamdctl usock 读配置，确认进程还活着"),
        ("9", "teamsyncd → APPL_DB", "LAG_TABLE:名字 写入 admin_status、oper_status、mtu、state=ok"),
        ("10", "teamsyncd → APPL_DB", "LAG_MEMBER_TABLE:名字:成员 写入 status=enabled 或 disabled"),
        ("11", "teamsyncd → STATE_DB", "LAG_TABLE|名字 写入同一组状态；删链路时两库一起删"),
        ("12", "APPL_DB → PortsOrch", "订阅之后调用 SAI create_lag 和 create_lag_member"),
    ]
    for index, (num, title, body) in enumerate(rows):
        col = index // 6
        row = index % 6
        left = 0.35 + col * 6.5
        top = 1.22 + row * 0.9
        box(slide, left, top, 6.3, 0.82, WHITE, radius=0.08)
        text(slide, left + 0.12, top + 0.08, 0.55, 0.6, [{"text": num, "size": 14, "bold": True, "color": BLUE}])
        text(slide, left + 0.65, top + 0.06, 5.45, 0.32, [{"text": title, "size": 12, "bold": True, "color": NAVY}])
        text(slide, left + 0.65, top + 0.38, 5.45, 0.38, [{"text": body, "size": 11, "color": INK}])
    notes(slide, "第 9 到 11 条是 teamsyncd 的发布。teammgrd 自己还会写 mtu、tpid、learn_mode、system_mac，那几条不表示成员是否转发。")


if __name__ == "__main__":
    build()
