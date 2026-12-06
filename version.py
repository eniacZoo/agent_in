#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
version.py — 版本号唯一来源（叶子模块，零依赖）

版本规则：
  主版本.次版本.修订号，主版本带一个代号。
  4.0.0「潮汐」：上下文像潮水，随任务涨起，到线就退，不漫堤。
  同一主版本内的修复与小改动用增量补丁发布（见 update.py），只改动到的文件进补丁。

update.py 用正则读取这里的 VERSION，不要改成别的写法。
"""

VERSION = "4.1.0"
CODENAME = "潮汐"
CODENAME_EN = "Tide"


def display():
    """横幅、-V 用的完整版本串。"""
    return f"{VERSION}「{CODENAME}」"
