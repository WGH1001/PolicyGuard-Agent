# -*- coding: utf-8 -*-
"""C1 验收：PI 导出包 SHA/坐标校验、幂等导入、36 篇仅外链口径、租户隔离表结构。"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from sqlalchemy import func, inspect

from backend import models as m
from backend.database import create_schema, get_engine, get_session_factory
from backend.services.policy_guard import (PolicyNotInterpretableError,
                                           assert_auto_interpretable,
                                           can_auto_interpret)
from scripts.import_pi_export import (LINK_ONLY_LABEL, PiPackageError,
                                      import_package, load_package,
                                      verify_package)

PACKAGE_DIR = Path(__file__).resolve().parents[1] / 'data' / 'migration' / 'pi_export_20261211'

pytestmark = pytest.mark.skipif(
    not PACKAGE_DIR.is_dir(),
    reason='PI 导出包不在本地（data/migration 不入 git）',
)


@pytest.fixture(scope='module')
def package():
    return load_package(PACKAGE_DIR)


@pytest.fixture(scope='module')
def verification():
    return verify_package(PACKAGE_DIR)


@pytest.fixture(scope='module')
def imported_db(package, tmp_path_factory):
    db_path = tmp_path_factory.mktemp('c1') / 'pi_import.db'
    engine = get_engine(f'sqlite:///{db_path.as_posix()}')
    create_schema(engine)
    session_factory = get_session_factory(engine)
    # 连续导入两次，验证幂等
    for _ in range(2):
        with session_factory() as session:
            import_package(session, package)
            session.commit()
    return session_factory


def test_package_verification_counts_and_sha(verification):
    assert verification['ok'] is True, verification['problems'][:10]
    counts = verification['counts']
    assert counts['policies'] == 167
    assert counts['policies_with_raw_text'] == 131
    assert counts['policies_without_raw_text'] == 36
    assert counts['files'] == 341
    assert counts['clauses'] == 19375
    assert counts['conditions'] == 177
    assert counts['sources_ledger'] == 14
    assert counts['sources_corpus'] == 1
    assert counts['regions'] == 6
    assert counts['industries'] == 8
    assert counts['policy_industries'] == 32
    assert counts['application_windows'] == 7
    assert counts['manifest_files_checked'] == counts['manifest_files'] == 353


def test_import_is_idempotent(imported_db):
    with imported_db() as session:
        expected = {
            m.Policy: 167,
            m.PolicyFile: 341,
            m.PolicyClause: 19375,
            m.PolicyCondition: 177,
            m.PolicySource: 15,
            m.Region: 6,
            m.Industry: 8,
            m.PolicyIndustry: 32,
            m.ApplicationWindow: 7,
            m.ImportBatch: 1,
        }
        for model, count in expected.items():
            actual = session.query(func.count()).select_from(model).scalar()
            assert actual == count, f'{model.__tablename__}: {actual} != {count}'


def test_link_only_policies_are_explicit_and_not_interpretable(imported_db):
    with imported_db() as session:
        link_only = session.query(m.Policy).filter(
            m.Policy.content_status == 'link_only'
        ).all()
        assert len(link_only) == 36
        assert all(row.raw_text_available is False for row in link_only)
        assert all(row.body_status_label == LINK_ONLY_LABEL for row in link_only)
        assert all(row.auto_interpretation_enabled is False for row in link_only)
        assert all(not (row.raw_text or '').strip() for row in link_only)

        full_text = session.query(m.Policy).filter(
            m.Policy.content_status == 'full_text'
        ).all()
        assert len(full_text) == 131
        assert all(row.raw_text_available is True for row in full_text)
        assert all(row.body_status_label is None for row in full_text)
        assert all(row.auto_interpretation_enabled is True for row in full_text)


def test_policy_raw_text_sha_matches(imported_db):
    with imported_db() as session:
        rows = session.query(m.Policy).filter(m.Policy.raw_text_available.is_(True)).all()
        assert len(rows) == 131
        for row in rows:
            digest = hashlib.sha256((row.raw_text or '').encode('utf-8')).hexdigest()
            assert digest == row.raw_text_sha256, row.policy_id


def test_clause_coordinates_match_source_text(imported_db):
    with imported_db() as session:
        files = {row.file_id: row.extracted_text or '' for row in session.query(m.PolicyFile).all()}
        clauses = session.query(m.PolicyClause).all()
        assert len(clauses) == 19375
        for clause in clauses:
            text = files.get(clause.file_id)
            assert text is not None, clause.clause_id
            assert 0 <= clause.char_start <= clause.char_end <= len(text), clause.clause_id
            assert text[clause.char_start:clause.char_end] == clause.text, clause.clause_id


def test_condition_quotes_match_policy_text(imported_db):
    with imported_db() as session:
        policies = {row.policy_id: row.raw_text or '' for row in session.query(m.Policy).all()}
        conditions = session.query(m.PolicyCondition).all()
        assert len(conditions) == 177
        for condition in conditions:
            digest = hashlib.sha256((condition.quote or '').encode('utf-8')).hexdigest()
            assert digest == condition.quote_sha256, condition.gold_id
            raw_text = policies[condition.policy_id]
            assert raw_text[condition.char_start:condition.char_end] == condition.quote, condition.gold_id


def test_link_only_policy_guard_blocks_auto_interpretation(imported_db):
    with imported_db() as session:
        link_only = session.query(m.Policy).filter(
            m.Policy.content_status == 'link_only'
        ).first()
        full_text = session.query(m.Policy).filter(
            m.Policy.content_status == 'full_text'
        ).first()
        assert link_only is not None and full_text is not None
        assert can_auto_interpret(link_only) is False
        assert can_auto_interpret(full_text) is True
        with pytest.raises(PolicyNotInterpretableError):
            assert_auto_interpretable(link_only)
        assert assert_auto_interpretable(full_text) is full_text


def test_global_policy_tables_have_no_tenant_id(imported_db):
    with imported_db() as session:
        connection = session.connection()
        for model in (m.Policy, m.PolicyFile, m.PolicyClause, m.PolicyCondition,
                      m.PolicySource, m.Region, m.Industry, m.PolicyIndustry,
                      m.ApplicationWindow):
            columns = {column['name'] for column in inspect(connection).get_columns(model.__tablename__)}
            assert 'tenant_id' not in columns, f'{model.__tablename__} 不应有 tenant_id'


def test_tenant_business_tables_are_tenant_scoped(imported_db):
    with imported_db() as session:
        connection = session.connection()
        for model in (m.Enterprise, m.EnterpriseProfile, m.PolicyMatch,
                      m.PolicySelfCheck, m.WatchlistItem, m.CalendarObligation,
                      m.QaRecord):
            columns = {column['name'] for column in inspect(connection).get_columns(model.__tablename__)}
            assert 'tenant_id' in columns, f'{model.__tablename__} 缺少 tenant_id'
            indexes = inspect(connection).get_indexes(model.__tablename__)
            assert any('tenant_id' in index['column_names'] for index in indexes), \
                f'{model.__tablename__} 缺少 tenant_id 索引'


def test_bad_package_is_rejected_before_import(tmp_path):
    bad_root = tmp_path / 'bad_package'
    bad_root.mkdir()
    # 缺 manifest/VERIFY 时 verify 应返回失败而不是抛未处理异常
    result = verify_package(bad_root)
    assert result['ok'] is False
    assert result['problems']
    with pytest.raises(PiPackageError):
        load_package(bad_root)
