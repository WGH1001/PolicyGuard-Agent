# -*- coding: utf-8 -*-
"""政策正文可用性与自动解读准入守卫。

36 篇仅外链政策必须在所有自动解读/引用/问答链路前被拦截；
本模块是 C4/C5 业务代码的统一入口，禁止调用方只看 raw_text 是否为空。
"""
from __future__ import annotations

from backend.models import Policy

LINK_ONLY_LABEL = '正文待补充（仅外链）'


class PolicyNotInterpretableError(ValueError):
    """政策无可用正文，禁止自动解读/引用。"""

    def __init__(self, policy: Policy):
        self.policy_id = getattr(policy, 'policy_id', '')
        super().__init__(
            f'政策 {self.policy_id} 标记为「{LINK_ONLY_LABEL}」，'
            '不进入自动解读、引用闸门或政策问答。'
        )


def can_auto_interpret(policy: Policy) -> bool:
    """只有 full_text + auto_interpretation_enabled + 非空正文三者同时满足才允许。"""
    return bool(
        policy is not None
        and policy.content_status == 'full_text'
        and policy.auto_interpretation_enabled
        and (policy.raw_text or '').strip()
    )


def assert_auto_interpretable(policy: Policy) -> Policy:
    """自动解读前的硬守卫；不满足直接抛出 PolicyNotInterpretableError。"""
    if not can_auto_interpret(policy):
        raise PolicyNotInterpretableError(policy)
    return policy
