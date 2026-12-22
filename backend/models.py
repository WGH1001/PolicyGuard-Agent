# -*- coding: utf-8 -*-
"""策衡（PolicyGuard）ORM。

全局政策库（来源/政策/文件/条款/条件/行业映射/申报窗口）所有租户共享；
企业画像、匹配、自评、台账、日历、问答严格按 tenant_id 隔离。
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (JSON, BigInteger, Boolean, CheckConstraint, Column,
                        Date, DateTime, ForeignKey, Index, Integer, Numeric,
                        String, Text, UniqueConstraint, create_engine, event,
                        text)
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(DeclarativeBase):
    pass


class Tenant(Base):
    """租户/客户：政策库全局共享，企业画像/匹配/台账/问答按租户隔离。"""
    __tablename__ = 'tenants'

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(64), nullable=False, unique=True)
    name = Column(String(128), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    users = relationship('User', back_populates='tenant')


class User(Base):
    """用户：三角色 admin（系统管理员）/ reviewer（审核用户）/ reader（普通用户）。"""
    __tablename__ = 'users'

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), nullable=False, unique=True)
    display_name = Column(String(128), nullable=False)
    role = Column(String(16), nullable=False)  # admin | reviewer | reader
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False)
    department_code = Column(String(64), nullable=True)
    position_code = Column(String(64), nullable=True)
    password_hash = Column(String(128), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    token_version = Column(Integer, nullable=False, default=1)
    last_login_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    tenant = relationship('Tenant', back_populates='users')


class AuditLog(Base):
    """安全审计日志：登录/导入/解读发布/复核/模型配置/导出。"""
    __tablename__ = 'audit_logs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_name = Column(String(64), nullable=False)
    role = Column(String(16), nullable=False)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=True)
    category = Column(String(32), nullable=True)  # user_operation|permission_change|approval_action|other_feature
    action = Column(String(64), nullable=False)
    target = Column(String(256), nullable=True)
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)

    __table_args__ = (
        Index('ix_audit_logs_category', 'category'),
    )


class PlatformSetting(Base):
    """全局平台品牌与安全策略配置（单行 id=1，仅 admin 可写）。"""
    __tablename__ = 'platform_settings'

    id = Column(Integer, primary_key=True)
    brand_title = Column(String(64), nullable=False, default='策衡')
    brand_subtitle = Column(String(128), nullable=False, default='企业政策资质预审')
    brand_logo_preset = Column(String(32), nullable=False, default='shield')
    brand_logo_data_url = Column(Text, nullable=True)
    brand_theme = Column(String(32), nullable=False, default='light')
    password_min_length = Column(Integer, nullable=False, default=8)
    password_require_upper = Column(Boolean, nullable=False, default=False)
    password_require_lower = Column(Boolean, nullable=False, default=False)
    password_require_digit = Column(Boolean, nullable=False, default=False)
    password_require_special = Column(Boolean, nullable=False, default=False)
    login_captcha_required = Column(Boolean, nullable=True)
    login_agreement_required = Column(Boolean, nullable=True)
    updated_by = Column(String(64), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)


class HttpTrafficLog(Base):
    """API 访问流量日志（纯 ASGI 中间件独立短会话写入，不含敏感体/凭据）。"""
    __tablename__ = 'http_traffic_logs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    method = Column(String(16), nullable=False)
    path = Column(String(256), nullable=False)
    query_redacted = Column(String(512), nullable=True)
    status_code = Column(Integer, nullable=False)
    latency_ms = Column(Integer, nullable=False, default=0)
    request_bytes = Column(Integer, nullable=False, default=0)
    response_bytes = Column(Integer, nullable=False, default=0)
    client_ip_masked = Column(String(64), nullable=True)
    user_agent = Column(String(256), nullable=True)
    user_name = Column(String(64), nullable=True)
    role = Column(String(16), nullable=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id', ondelete='SET NULL'), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)

    __table_args__ = (
        Index('ix_http_traffic_logs_path', 'path'),
        Index('ix_http_traffic_logs_status_code', 'status_code'),
        Index('ix_http_traffic_logs_created_at', 'created_at'),
        Index('ix_http_traffic_logs_tenant_id', 'tenant_id'),
    )


class UserNotification(Base):
    """C8.5b 多类型用户通知：严格按 (tenant_id, recipient_user_id) 隔离。"""
    __tablename__ = 'user_notifications'

    id = Column(Integer, primary_key=True, autoincrement=True)
    notification_id = Column(String(64), nullable=False, unique=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    recipient_user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    category = Column(String(32), nullable=False)  # task_progress | permission | review | other
    title = Column(String(160), nullable=False)
    content = Column(Text, nullable=False)
    related_type = Column(String(32), nullable=True)  # policy | review | watchlist | calendar | user | security
    related_id = Column(String(64), nullable=True)
    link_path = Column(String(256), nullable=True)
    dedupe_key = Column(String(128), nullable=True)
    is_read = Column(Boolean, nullable=False, default=False)
    read_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)

    __table_args__ = (
        Index('ix_user_notif_tenant_user_read_created', 'tenant_id', 'recipient_user_id', 'is_read', 'created_at'),
        Index('ix_user_notif_dedupe_key', 'dedupe_key'),
    )


class TenantDictionary(Base):
    """C8.5b 租户字典管理：功能分类与用户分组（部门/职位）。"""
    __tablename__ = 'tenant_dictionaries'

    id = Column(Integer, primary_key=True, autoincrement=True)
    dict_id = Column(String(64), nullable=False, unique=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    dict_type = Column(String(32), nullable=False)  # feature_category | department | position
    code = Column(String(64), nullable=False)
    label = Column(String(64), nullable=False)
    description = Column(String(256), nullable=True)
    sort_order = Column(Integer, nullable=False, default=0)
    enabled = Column(Boolean, nullable=False, default=True)
    created_by = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    __table_args__ = (
        UniqueConstraint('tenant_id', 'dict_type', 'code', name='uq_tenant_dict_type_code'),
        Index('ix_tenant_dict_tenant_type', 'tenant_id', 'dict_type'),
    )


class UserModelConfig(Base):
    """用户级模型覆盖（可选）；系统默认仍由 config/models.yaml + env 决定。"""
    __tablename__ = 'user_model_configs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, unique=True, index=True)
    provider_name = Column(String(64), nullable=False, default='自定义服务商')
    base_url = Column(String(256), nullable=False)
    api_key_cipher = Column(Text, nullable=False)
    model_flash = Column(String(128), nullable=False)
    model_flagship = Column(String(128), nullable=False)
    flash_prompt_price_per_m = Column(Numeric(14, 6), nullable=True)
    flash_completion_price_per_m = Column(Numeric(14, 6), nullable=True)
    flagship_prompt_price_per_m = Column(Numeric(14, 6), nullable=True)
    flagship_completion_price_per_m = Column(Numeric(14, 6), nullable=True)
    supports_reasoning_effort = Column(Boolean, nullable=False, default=False)
    enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    user = relationship('User')


class ModelPricingConfig(Base):
    """C9.10 · 管理员全局模型参考单价表（单位：元 / 百万 Tokens，大小写不敏感唯一）。"""
    __tablename__ = 'model_pricing_configs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    model_name = Column(String(128), nullable=False)
    model_name_cf = Column(String(128), nullable=False, unique=True, index=True)
    prompt_price_per_m = Column(Numeric(14, 6), nullable=False)
    completion_price_per_m = Column(Numeric(14, 6), nullable=False)
    currency = Column(String(12), nullable=False, default='CNY')
    updated_by = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)


# =============================================================================
# 全局政策库（所有租户共享；仅 admin 维护、reviewer/admin 复核）
# =============================================================================

class Region(Base):
    """地区字典（省/市/区），供画像与政策匹配使用。"""
    __tablename__ = 'regions'

    region_code = Column(String(16), primary_key=True)
    region_name = Column(String(128), nullable=False)
    parent_code = Column(String(16), nullable=True)
    level = Column(String(32), nullable=True)  # national/provincial/municipal/district
    aliases = Column(Text, nullable=True)


class Industry(Base):
    """行业字典（GB/T 4754 门类/大类），供画像与政策匹配使用。"""
    __tablename__ = 'industries'

    industry_code = Column(String(16), primary_key=True)
    industry_name = Column(String(128), nullable=False)
    parent_code = Column(String(16), nullable=True)
    aliases = Column(Text, nullable=True)
    is_selectable = Column(Boolean, nullable=False, default=True)


class PolicySource(Base):
    """来源台账：官方门户/政策文件/语料来源；全局共享，admin 维护。"""
    __tablename__ = 'policy_sources'

    source_id = Column(String(64), primary_key=True)
    source_name = Column(String(256), nullable=False)
    source_type = Column(String(64), nullable=True)
    publisher = Column(String(256), nullable=True)
    source_url = Column(Text, nullable=True)
    access_mode = Column(String(64), nullable=True)
    level = Column(String(32), nullable=True)  # national/provincial/municipal...
    region_scope = Column(String(64), nullable=True)
    owner = Column(String(64), nullable=True)
    status = Column(String(32), nullable=True)
    update_frequency = Column(String(64), nullable=True)
    last_checked = Column(Date, nullable=True)
    last_check_status = Column(String(32), nullable=True)  # ok | fake_ip | unreachable | http_error | ssrf_blocked
    last_check_error = Column(Text, nullable=True)
    last_checked_at = Column(DateTime, nullable=True)
    last_success_at = Column(DateTime, nullable=True)
    notes = Column(Text, nullable=True)
    origin = Column(String(32), nullable=True)  # ledger | corpus
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)


class Policy(Base):
    """政策主表（全局共享）。

    content_status:
        - full_text：有正文，可进入自动解读与引用闸门；
        - link_only：仅外链，正文待补充，禁止自动解读/引用。
    """
    __tablename__ = 'policies'

    policy_id = Column(String(64), primary_key=True)
    title = Column(String(512), nullable=False)
    issuer = Column(String(256), nullable=True)
    document_no = Column(String(128), nullable=True)
    policy_type = Column(String(64), nullable=True)
    source_id = Column(String(64), ForeignKey('policy_sources.source_id'), nullable=True, index=True)
    source_url = Column(Text, nullable=True)
    region_code = Column(String(16), ForeignKey('regions.region_code'), nullable=True, index=True)
    region_name = Column(String(128), nullable=True)
    published_at = Column(Date, nullable=True)
    effective_from = Column(Date, nullable=True)
    effective_to = Column(Date, nullable=True)
    deadline = Column(Date, nullable=True)
    status = Column(String(32), nullable=True)
    review_status = Column(String(32), nullable=True)
    origin = Column(String(32), nullable=True)  # fixture | liaoning_csv ...
    revision_of = Column(String(64), nullable=True)
    supersedes = Column(String(64), nullable=True)
    raw_text = Column(Text, nullable=True)
    raw_text_available = Column(Boolean, nullable=False, default=False)
    raw_text_sha256 = Column(String(64), nullable=True)
    content_status = Column(String(16), nullable=False, default='link_only', index=True)
    body_status_label = Column(String(64), nullable=True)
    auto_interpretation_enabled = Column(Boolean, nullable=False, default=False)
    eligible_subjects = Column(JSON(none_as_null=True), nullable=True)  # ['enterprise'] | ['research_team'] | ['consortium'] | 多标签 | NULL
    last_verified_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    __table_args__ = (
        CheckConstraint("content_status IN ('full_text', 'link_only')",
                        name='ck_policy_content_status'),
        CheckConstraint('NOT (content_status = \'link_only\' AND auto_interpretation_enabled)',
                        name='ck_link_only_not_interpretable'),
        CheckConstraint("content_status != 'link_only' OR body_status_label IS NOT NULL",
                        name='ck_link_only_has_label'),
    )

    files = relationship('PolicyFile', back_populates='policy',
                         cascade='all, delete-orphan', passive_deletes=True)
    clauses = relationship('PolicyClause', back_populates='policy',
                           cascade='all, delete-orphan', passive_deletes=True)


class PolicyFile(Base):
    """政策原文/附件文件；sha256 为文件字节 SHA，extracted_sha256 为抽取文本 SHA。"""
    __tablename__ = 'policy_files'

    file_id = Column(String(160), primary_key=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id', ondelete='CASCADE'),
                       nullable=False, index=True)
    role = Column(String(32), nullable=True)
    storage_key = Column(Text, nullable=True)
    sha256 = Column(String(64), nullable=True, index=True)
    extracted_sha256 = Column(String(64), nullable=True)
    extracted_text = Column(Text, nullable=True)
    mime_type = Column(String(128), nullable=True)
    byte_size = Column(BigInteger, nullable=True)
    parse_status = Column(String(32), nullable=True)
    parse_error = Column(Text, nullable=True)
    origin = Column(String(32), nullable=True)
    source_url = Column(Text, nullable=True)
    fetched_at = Column(DateTime, nullable=True)

    policy = relationship('Policy', back_populates='files')


class PolicyClause(Base):
    """条款坐标：text 必须等于所属文件 extracted_text[char_start:char_end]。"""
    __tablename__ = 'policy_clauses'

    clause_id = Column(String(160), primary_key=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id', ondelete='CASCADE'),
                       nullable=False, index=True)
    file_id = Column(String(160), ForeignKey('policy_files.file_id', ondelete='CASCADE'),
                     nullable=False, index=True)
    seq = Column(Integer, nullable=False)
    source_seq = Column(Integer, nullable=True)
    clause_no = Column(String(64), nullable=True)
    char_start = Column(Integer, nullable=False)
    char_end = Column(Integer, nullable=False)
    text = Column(Text, nullable=False)
    source_sha256 = Column(String(64), nullable=True)
    origin = Column(String(32), nullable=True)
    page_no = Column(String(32), nullable=True)
    path = Column(Text, nullable=True)
    member_path = Column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint('file_id', 'seq', name='uq_policy_clause_file_seq'),
        Index('ix_policy_clause_policy_seq', 'policy_id', 'seq'),
    )

    policy = relationship('Policy', back_populates='clauses')


class PolicyCondition(Base):
    """黄金条件（177 条）：quote 必须命中政策原文，quote_sha256 必须一致。"""
    __tablename__ = 'policy_conditions'

    gold_id = Column(String(64), primary_key=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id', ondelete='CASCADE'),
                       nullable=False, index=True)
    candidate_id = Column(String(64), nullable=True)
    article_locator = Column(String(128), nullable=True)
    authority_title = Column(String(256), nullable=True)
    condition_kind = Column(String(32), nullable=True)
    condition_source_kind = Column(String(64), nullable=True)
    dedup_group = Column(String(128), nullable=True)
    group_key = Column(String(128), nullable=True)
    group_logic = Column(String(32), nullable=True)
    subject = Column(String(32), nullable=True)
    quote = Column(Text, nullable=False)
    quote_sha256 = Column(String(64), nullable=False)
    char_start = Column(Integer, nullable=True)
    char_end = Column(Integer, nullable=True)
    label_note = Column(Text, nullable=True)
    field_key = Column(String(64), nullable=True)
    field_type = Column(String(64), nullable=True)
    operator = Column(String(32), nullable=True)
    threshold_raw = Column(String(128), nullable=True)
    threshold_unit = Column(String(32), nullable=True)
    threshold_value_num = Column(Numeric(18, 6), nullable=True)
    threshold_value_text = Column(String(128), nullable=True)
    threshold_value_upper_num = Column(Numeric(18, 6), nullable=True)
    time_basis = Column(String(128), nullable=True)
    item_id = Column(String(64), nullable=True)


class PolicyIndustry(Base):
    """政策-行业映射（多对多）。"""
    __tablename__ = 'policy_industries'

    policy_id = Column(String(64), ForeignKey('policies.policy_id', ondelete='CASCADE'),
                       primary_key=True)
    industry_code = Column(String(16), ForeignKey('industries.industry_code'),
                           primary_key=True)
    industry_name = Column(String(128), nullable=True)


class ApplicationWindow(Base):
    """申报窗口：常年/分批/截止日期。"""
    __tablename__ = 'application_windows'

    window_id = Column(String(64), primary_key=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id', ondelete='CASCADE'),
                       nullable=False, index=True)
    batch_no = Column(String(64), nullable=True)
    open_at = Column(Date, nullable=True)
    close_at = Column(Date, nullable=True)


class ImportBatch(Base):
    """数据包导入批次（幂等重跑时更新同一 package_id）。"""
    __tablename__ = 'import_batches'

    package_id = Column(String(64), primary_key=True)
    package_created_at = Column(String(64), nullable=True)
    imported_at = Column(DateTime, nullable=False, default=datetime.now)
    verify_ok = Column(Boolean, nullable=False, default=False)
    counts = Column(JSON, nullable=True)


# =============================================================================
# 租户隔离业务表（全部带 tenant_id，禁止跨租户查询）
# =============================================================================

class Enterprise(Base):
    """企业档案：按租户隔离（同一租户 ≤20 个未归档，同时 ≤1 个激活）。"""
    __tablename__ = 'enterprises'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False, index=True)
    name = Column(String(256), nullable=False)
    subject_type = Column(String(32), nullable=False, default='enterprise', index=True)  # enterprise | research_team
    unified_social_credit_code = Column(String(64), nullable=True, index=True)
    region_code = Column(String(16), nullable=True)
    industry_code = Column(String(16), nullable=True)
    employee_count = Column(Integer, nullable=True)
    established_at = Column(Date, nullable=True)
    profile_status = Column(String(32), nullable=False, default='draft')
    is_active = Column(Boolean, nullable=False, default=False)
    archived_at = Column(DateTime, nullable=True)
    created_by = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    __table_args__ = (
        UniqueConstraint('tenant_id', 'name', name='uq_enterprise_tenant_name'),
        Index('ix_enterprise_tenant_region', 'tenant_id', 'region_code'),
        Index('ix_enterprise_tenant_archived', 'tenant_id', 'archived_at'),
        Index('ix_enterprise_tenant_active', 'tenant_id', 'is_active'),
        Index(
            'uq_enterprise_tenant_single_active',
            'tenant_id',
            unique=True,
            sqlite_where=text('is_active = 1 AND archived_at IS NULL'),
            postgresql_where=text('is_active = true AND archived_at IS NULL'),
        ),
    )


class EnterpriseProfile(Base):
    """企业画像：属性三态、政策类型、资质、关键词与来源追溯；按租户隔离。"""
    __tablename__ = 'enterprise_profiles'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False, index=True)
    enterprise_id = Column(Integer, ForeignKey('enterprises.id', ondelete='CASCADE'),
                           nullable=False, unique=True)
    region_code = Column(String(16), nullable=True)
    industry_code = Column(String(16), nullable=True)
    scale = Column(String(64), nullable=True)
    policy_types = Column(JSON, nullable=True)
    qualifications = Column(JSON, nullable=True)
    keywords = Column(JSON, nullable=True)
    research_meta = Column(JSON(none_as_null=True), nullable=True)  # 高校/科研团队公开学术与团队元数据（9 键白名单）
    attributes = Column(JSON, nullable=True)  # {field: KNOWN|UNKNOWN|NOT_APPLICABLE}
    provenance = Column(JSON, nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)


class PolicyMatch(Base):
    """政策匹配结果：按租户+企业隔离，保留命中原因与条件。"""
    __tablename__ = 'policy_matches'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False, index=True)
    enterprise_id = Column(Integer, ForeignKey('enterprises.id', ondelete='CASCADE'),
                           nullable=False, index=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id'), nullable=False, index=True)
    score = Column(Numeric(6, 4), nullable=False, default=0)
    band = Column(String(16), nullable=True)  # strong | possible | low
    reasons = Column(JSON, nullable=True)
    matched_conditions = Column(JSON, nullable=True)
    computed_at = Column(DateTime, nullable=False, default=datetime.now)

    __table_args__ = (
        UniqueConstraint('tenant_id', 'enterprise_id', 'policy_id',
                         name='uq_match_tenant_enterprise_policy'),
    )


class PolicySelfCheck(Base):
    """企业自评：按租户隔离，只汇总“否/不确定”项，每次提交只追加保留历史版本。"""
    __tablename__ = 'policy_self_checks'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False, index=True)
    enterprise_id = Column(Integer, ForeignKey('enterprises.id', ondelete='CASCADE'),
                           nullable=False, index=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id'), nullable=False, index=True)
    version_no = Column(Integer, nullable=False, default=1)
    answers = Column(JSON, nullable=True)
    missing = Column(JSON, nullable=True)
    uncertain_items = Column(JSON, nullable=True)
    note = Column(Text, nullable=True)
    created_by = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)

    __table_args__ = (
        Index('ix_self_check_tenant_ent_pol', 'tenant_id', 'enterprise_id', 'policy_id', 'id'),
    )


class WatchlistItem(Base):
    """关注台账：按租户+企业隔离，严格五态流转，history 只追加。"""
    __tablename__ = 'watchlist_items'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False, index=True)
    enterprise_id = Column(Integer, ForeignKey('enterprises.id', ondelete='CASCADE'),
                           nullable=False, index=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id'), nullable=False, index=True)
    status = Column(String(32), nullable=False, default='evaluating')
    owner = Column(String(64), nullable=True)
    target_deadline = Column(Date, nullable=True)
    note = Column(Text, nullable=True)
    history = Column(JSON, nullable=True)
    acknowledged_version = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    __table_args__ = (
        UniqueConstraint('tenant_id', 'enterprise_id', 'policy_id',
                         name='uq_watch_tenant_enterprise_policy'),
        Index('ix_watch_tenant_ent_status', 'tenant_id', 'enterprise_id', 'status'),
    )


class CalendarObligation(Base):
    """申报日历义务：按租户+企业隔离，区分机会型申报窗口与强制合规义务。"""
    __tablename__ = 'calendar_obligations'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False, index=True)
    enterprise_id = Column(Integer, ForeignKey('enterprises.id', ondelete='CASCADE'),
                           nullable=False, index=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id'), nullable=False, index=True)
    window_id = Column(String(64), ForeignKey('application_windows.window_id'), nullable=True)
    title = Column(String(256), nullable=True)
    obligation_type = Column(String(32), nullable=False, default='opportunity_window')
    sub_type = Column(String(32), nullable=True)
    open_at = Column(Date, nullable=True)
    due_at = Column(Date, nullable=True)
    remind_at = Column(Date, nullable=True)
    remind_level = Column(String(16), nullable=True)
    source_clause_id = Column(String(160), nullable=True)
    status = Column(String(32), nullable=False, default='pending')
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    __table_args__ = (
        UniqueConstraint('tenant_id', 'enterprise_id', 'policy_id', 'window_id',
                         name='uq_calendar_tenant_enterprise_policy_window'),
        Index('ix_calendar_tenant_ent_due', 'tenant_id', 'enterprise_id', 'due_at'),
        Index(
            'uq_calendar_no_win_tenant_ent_pol_type',
            'tenant_id',
            'enterprise_id',
            'policy_id',
            'obligation_type',
            unique=True,
            sqlite_where=text('window_id IS NULL'),
            postgresql_where=text('window_id IS NULL'),
        ),
    )


class QaRecord(Base):
    """政策问答记录：按租户隔离，支持单条撤回、会话清空与原地重新生成，引用与附件摘要存 JSON。"""
    __tablename__ = 'qa_records'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False, index=True)
    enterprise_id = Column(Integer, ForeignKey('enterprises.id', ondelete='SET NULL'),
                           nullable=True, index=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id'), nullable=True, index=True)
    session_id = Column(Integer, ForeignKey('qa_sessions.id', ondelete='SET NULL'), nullable=True, index=True)
    question = Column(Text, nullable=False)
    question_type = Column(String(32), nullable=True)
    answer = Column(Text, nullable=True)
    refused = Column(Boolean, nullable=False, default=False)
    refusal_reason = Column(String(64), nullable=True)
    policy_version = Column(String(64), nullable=True)
    citations = Column(JSON, nullable=True)
    facts = Column(JSON, nullable=True)
    attachments_json = Column(JSON, nullable=True)
    react_steps_json = Column(JSON, nullable=True)
    suggested_questions_json = Column(JSON, nullable=True)
    model_env = Column(String(64), nullable=True)
    model_name = Column(String(128), nullable=True)
    created_by = Column(String(64), nullable=True)
    latency_ms = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)

    __table_args__ = (
        Index('ix_qa_tenant_ent_created', 'tenant_id', 'enterprise_id', 'created_at'),
        Index('ix_qa_tenant_policy', 'tenant_id', 'policy_id', 'id'),
    )


class PolicyInterpretation(Base):
    """五段式政策解读：按租户+企业隔离，只读已发布版本，变更/失败走人工复核。"""
    __tablename__ = 'policy_interpretations'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False, index=True)
    enterprise_id = Column(Integer, ForeignKey('enterprises.id', ondelete='CASCADE'),
                           nullable=False, index=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id', ondelete='CASCADE'),
                       nullable=False, index=True)
    policy_version = Column(String(64), nullable=False)
    status = Column(String(32), nullable=False, default='pending_review')  # published|pending_review|rejected|superseded
    is_current = Column(Boolean, nullable=False, default=True)
    sections = Column(JSON, nullable=False)
    citations = Column(JSON, nullable=True)
    facts = Column(JSON, nullable=True)
    errors = Column(JSON, nullable=True)
    review_code = Column(String(64), nullable=True, index=True)
    model_env = Column(String(64), nullable=True)
    model_name = Column(String(128), nullable=True)
    created_by = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    published_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    __table_args__ = (
        Index('ix_interp_tenant_ent_pol_curr', 'tenant_id', 'enterprise_id', 'policy_id', 'is_current'),
        Index('ix_interp_pol_status', 'policy_id', 'status'),
    )


class PolicyReviewTask(Base):
    """全局政策复核队列：引用失败/高风险解读；仅 reviewer/admin 处理。"""
    __tablename__ = 'policy_review_tasks'

    id = Column(Integer, primary_key=True, autoincrement=True)
    review_code = Column(String(64), nullable=True, unique=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id', ondelete='CASCADE'),
                       nullable=False, index=True)
    review_type = Column(String(48), nullable=False, default='citation_validation_failed')
    risk_level = Column(String(16), nullable=False, default='high')
    status = Column(String(32), nullable=False, default='pending')
    reason = Column(Text, nullable=True)
    summary = Column(JSON, nullable=True)
    interpretation_id = Column(Integer, ForeignKey('policy_interpretations.id', ondelete='SET NULL'),
                               nullable=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id', ondelete='SET NULL'), nullable=True)
    enterprise_id = Column(Integer, ForeignKey('enterprises.id', ondelete='SET NULL'), nullable=True)
    history = Column(JSON, nullable=True)
    assignee = Column(String(64), nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=True, default=datetime.now, onupdate=datetime.now)
    resolved_at = Column(DateTime, nullable=True)
    resolved_by = Column(String(64), nullable=True)

    __table_args__ = (
        Index('ix_review_type_status', 'review_type', 'status'),
    )


def _utc_now() -> datetime:
    """返回无时区信息的 UTC 时间（兼容 SQLite 与 PG16 DateTime，避免 Python 3.12 utcnow 警告）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class LlmUsageLog(Base):
    """C9.5 · 全链路 LLM Token 用量与参考成本明细表（零 prompt/敏感明文）。"""
    __tablename__ = 'llm_usage_logs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'), nullable=True, index=True)
    module = Column(String(32), nullable=False, index=True)  # interpretation | qa | enterprise_intake | other
    target_id = Column(String(64), nullable=True, index=True)
    call_type = Column(String(16), nullable=False, default='chat')  # chat | chat_stream | embed
    model_name = Column(String(128), nullable=False, index=True)
    prompt_tokens = Column(Integer, nullable=False, default=0)
    completion_tokens = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)
    estimated_cost = Column(Numeric(12, 6), nullable=True)  # 未配单价存 NULL，严禁虚报 0
    currency = Column(String(12), nullable=False, default='CNY')
    pricing_matched = Column(Boolean, nullable=False, default=False)
    usage_estimated = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=_utc_now, index=True)

    tenant = relationship('Tenant')


class PolicyDiscoveryRun(Base):
    """C9.6a · 官方栏目巡检与 URL 抓取批次回执表（全局共享，admin 操作）。"""
    __tablename__ = 'policy_discovery_runs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(String(64), nullable=False, unique=True)
    run_type = Column(String(32), nullable=False, index=True)  # channel_patrol | url_fetch | ai_discovery | scheduled_patrol
    channel_id = Column(String(64), nullable=True, index=True)
    query_text = Column(String(256), nullable=True)
    status = Column(String(24), nullable=False, default='running')  # running | completed | partial_failed | failed
    fetched_count = Column(Integer, nullable=False, default=0)
    new_candidates_count = Column(Integer, nullable=False, default=0)
    duplicate_count = Column(Integer, nullable=False, default=0)
    error_count = Column(Integer, nullable=False, default=0)
    alerts_json = Column(JSON, nullable=True)
    triggered_by = Column(String(64), nullable=True)
    started_at = Column(DateTime, nullable=False, default=_utc_now, index=True)
    finished_at = Column(DateTime, nullable=True)


class PolicyDiscoveryCandidate(Base):
    """C9.6a · 政策发现候选池（验活抽取 + 查重预填后待管理员勾选入库）。"""
    __tablename__ = 'policy_discovery_candidates'

    id = Column(Integer, primary_key=True, autoincrement=True)
    candidate_id = Column(String(64), nullable=False, unique=True)
    run_id = Column(String(64), ForeignKey('policy_discovery_runs.run_id', ondelete='SET NULL'),
                    nullable=True, index=True)
    discovery_mode = Column(String(32), nullable=False, index=True)  # channel_patrol | url_import | ai_discovery
    channel_id = Column(String(64), nullable=True, index=True)
    source_id = Column(String(64), ForeignKey('policy_sources.source_id', ondelete='SET NULL'),
                       nullable=True, index=True)
    source_url = Column(Text, nullable=True)
    final_url = Column(Text, nullable=True)
    verification_status = Column(String(32), nullable=False, default='verified', index=True)
    verification_error = Column(Text, nullable=True)
    dup_status = Column(String(32), nullable=False, default='new', index=True)  # new | duplicate_url | duplicate_sha256
    duplicate_policy_id = Column(String(64), nullable=True)
    raw_ext = Column(String(16), nullable=True)
    file_sha256 = Column(String(64), nullable=True, index=True)
    text_sha256 = Column(String(64), nullable=True, index=True)
    storage_temp_key = Column(Text, nullable=True)
    extracted_preview = Column(Text, nullable=True)
    title = Column(String(512), nullable=True)
    issuer = Column(String(256), nullable=True)
    document_no = Column(String(128), nullable=True)
    region_code = Column(String(16), nullable=True, index=True)
    region_name = Column(String(128), nullable=True)
    policy_type = Column(String(64), nullable=True)
    industry_codes_json = Column(JSON, nullable=True)
    published_at = Column(String(32), nullable=True)
    effective_from = Column(String(32), nullable=True)
    effective_to = Column(String(32), nullable=True)
    deadline = Column(String(32), nullable=True)
    status = Column(String(24), nullable=False, default='pending', index=True)  # pending | imported | ignored | rejected
    imported_policy_id = Column(String(64), nullable=True)
    reviewed_by = Column(String(64), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utc_now, index=True)
    updated_at = Column(DateTime, nullable=False, default=_utc_now, onupdate=_utc_now)


class QaSession(Base):
    """C9.12 · 政策问答独立会话表：支持同政策多会话、置顶、重命名、搜索与整会话删除。"""
    __tablename__ = 'qa_sessions'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False, index=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id'), nullable=True, index=True)
    title = Column(String(160), nullable=False)
    is_pinned = Column(Boolean, nullable=False, default=False, index=True)
    pinned_at = Column(DateTime, nullable=True)
    created_by = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utc_now)
    updated_at = Column(DateTime, nullable=False, default=_utc_now, onupdate=_utc_now, index=True)

    __table_args__ = (
        Index('ix_qa_sessions_tenant_pin_upd', 'tenant_id', 'is_pinned', 'updated_at'),
    )


class QaAttachment(Base):
    """C9.11 · 政策问答多附件沙盒表：按租户与会话隔离，支持托盘暂存与随消息绑定。"""
    __tablename__ = 'qa_attachments'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False, index=True)
    policy_id = Column(String(64), ForeignKey('policies.policy_id'), nullable=True, index=True)
    session_id = Column(Integer, ForeignKey('qa_sessions.id', ondelete='SET NULL'), nullable=True, index=True)
    record_id = Column(Integer, ForeignKey('qa_records.id', ondelete='SET NULL'), nullable=True, index=True)
    filename = Column(String(255), nullable=False)
    file_ext = Column(String(16), nullable=False)
    file_size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    storage_path = Column(String(500), nullable=False)
    extracted_text = Column(Text, nullable=True)
    char_count = Column(Integer, nullable=False, default=0)
    created_by = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utc_now)

    __table_args__ = (
        Index('ix_qa_att_tenant_policy_record', 'tenant_id', 'policy_id', 'record_id'),
    )


def get_default_database_url() -> str:
    """优先 DATABASE_URL；否则本地 SQLite（data/policyguard.db），仅开发用。"""
    env_url = os.environ.get('DATABASE_URL')
    if env_url and env_url.strip():
        return env_url.strip()
    db_file = Path(__file__).resolve().parent.parent / 'data' / 'policyguard.db'
    db_file.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{db_file.as_posix()}"


def apply_sqlite_pragmas(engine) -> None:
    """SQLite 连接级 PRAGMA：WAL + 外键；PG 方言直接跳过。"""
    if engine is None or getattr(engine.dialect, 'name', '') != 'sqlite':
        return

    @event.listens_for(engine, 'connect')
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA foreign_keys=ON')
        cursor.close()
