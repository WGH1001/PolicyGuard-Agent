import http, { del, get, patch, post, put } from './http'
import { postSseStream, type SseErrorInfo } from './sse'
import { downloadBlob, extractBlobErrorDetail, parseContentDisposition } from './download'
import type {
  AdminUserCreatePayload,
  AdminUserOut,
  AdminUserResetPasswordPayload,
  AdminUserUpdatePayload,
  AgentManifest,
  AgreementResponse,
  AuditLogListResponse,
  CalendarListResponse,
  CalendarObligationItem,
  CalendarObligationUpdatePayload,
  CalendarSyncResponse,
  CaptchaResponse,
  ChangePasswordRequest,
  ChangePasswordResponse,
  DictionaryCreatePayload,
  DictionaryItem,
  DictionarySummary,
  DictionaryUpdatePayload,
  CoreDictionaryKind,
  CoreDictionaryDetailOut,
  DiscoveryAiSearchPayload,
  DiscoveryAiSearchResponse,
  DiscoveryBatchIgnoreResponse,
  DiscoveryBatchImportItemPayload,
  DiscoveryBatchImportResponse,
  DiscoveryBatchRestoreResponse,
  DiscoveryCandidateItem,
  DiscoveryCandidateListResponse,
  DiscoveryChannelListResponse,
  DiscoveryClearAiResponse,
  DiscoveryPatrolResponse,
  DiscoveryRestoreResponse,
  DiscoveryRunListResponse,
  EnterpriseCreatePayload,
  EnterpriseFacets,
  EnterpriseItem,
  EnterpriseListResponse,
  EnterpriseUpdatePayload,
  HandoutAvailableListResponse,
  HandoutBatchPayload,
  HandoutBatchResponse,
  HandoutResponse,
  HealthReadyResponse,
  MatchExportPayload,
  InterpretationResponse,
  LlmUsageLogListOut,
  LlmUsageQueryParams,
  LlmUsageSummaryOut,
  ModelPricingDeleteOut,
  ModelPricingListOut,
  ModelPricingUpsertOut,
  ModelPricingUpsertPayload,
  LoginExtraPayload,
  LoginResponse,
  MatchResponse,
  MatchSummaryResponse,
  MeResponse,
  NotificationItem,
  NotificationListResponse,
  PlatformBranding,
  PlatformBrandingUpdatePayload,
  PolicyBackfillBatchResponse,
  PolicyBackfillUrlResponse,
  PolicyDetailResponse,
  PolicyDiffResponse,
  PolicyFacetsResponse,
  PolicyFetchUrlResponse,
  PolicyImportResult,
  PolicyImportUrlPayload,
  PolicyListItem,
  PolicyListResponse,
  PolicySourceCheckResponse,
  PolicySourceCreatePayload,
  PolicySourceItem,
  PolicySourceListResponse,
  PolicyUpdateBatchResponse,
  PolicyUpdateCheckResponse,
  PolicyVersionsResponse,
  ProfileConfirmPayload,
  QaAskPayload,
  QaAttachmentDeleteResponse,
  QaAttachmentItem,
  QaPolicyOption,
  QaReactStep,
  QaRecordDeleteResponse,
  QaRecordItem,
  QaRecordListResponse,
  QaSessionClearResponse,
  QaSessionCreatePayload,
  QaSessionDeleteResponse,
  QaSessionItem,
  QaSessionListResponse,
  QaSessionUpdatePayload,
  QaStreamDeltaEvent,
  QaStreamMetaEvent,
  ReviewDecisionPayload,
  ReviewDecisionResponse,
  ReviewListResponse,
  ReviewTaskDetail,
  SearchResponse,
  SecurityPolicy,
  SecurityPolicyUpdatePayload,
  SelfCheckResponse,
  SelfCheckSubmitPayload,
  SmartIntakePayload,
  SmartIntakeResponse,
  TenantCreatePayload,
  TenantOption,
  TenantOut,
  TenantUpdatePayload,
  TrafficLogListResponse,
  UserModelConfigOut,
  UserModelConfigSavePayload,
  UserModelConfigTestPayload,
  UserModelConfigTestResult,
  WatchlistChangesListResponse,
  WatchlistClaimPayload,
  WatchlistDeleteResponse,
  WatchlistHistoryResponse,
  WatchlistItem,
  WatchlistListResponse,
  WatchlistUpdatePayload,
} from './types'

export const authApi = {
  getCaptcha(): Promise<CaptchaResponse> {
    return get<CaptchaResponse>('/auth/captcha')
  },
  getAgreement(): Promise<AgreementResponse> {
    return get<AgreementResponse>('/auth/agreement')
  },
  login(username: string, password: string, extra?: LoginExtraPayload): Promise<LoginResponse> {
    return post<LoginResponse>('/auth/login', {
      username,
      password,
      ...(extra || {}),
    })
  },
  me(): Promise<MeResponse> {
    return get<MeResponse>('/auth/me')
  },
  logout(): Promise<{ ok: boolean; cleared_ai_candidates: number }> {
    return post<{ ok: boolean; cleared_ai_candidates: number }>('/auth/logout')
  },
  async changePassword(payload: ChangePasswordRequest): Promise<ChangePasswordResponse> {
    return post<ChangePasswordResponse>('/auth/password', payload)
  },
  getTenantOptions(): Promise<TenantOption[]> {
    return get<TenantOption[]>('/auth/tenants/options')
  },
  listTenants(): Promise<TenantOut[]> {
    return get<TenantOut[]>('/auth/tenants')
  },
  createTenant(payload: TenantCreatePayload): Promise<TenantOut> {
    return post<TenantOut>('/auth/tenants', payload)
  },
  updateTenant(tenantId: number, payload: TenantUpdatePayload): Promise<TenantOut> {
    return patch<TenantOut>(`/auth/tenants/${tenantId}`, payload)
  },
  listUsers(params?: {
    tenant_id?: number
    role?: string
    department_code?: string
    position_code?: string
    include_inactive?: boolean
    keyword?: string
  }): Promise<AdminUserOut[]> {
    return get<AdminUserOut[]>('/auth/users', { params })
  },
  createUser(payload: AdminUserCreatePayload): Promise<AdminUserOut> {
    return post<AdminUserOut>('/auth/users', payload)
  },
  updateUser(userId: number, payload: AdminUserUpdatePayload): Promise<AdminUserOut> {
    return patch<AdminUserOut>(`/auth/users/${userId}`, payload)
  },
  resetUserPassword(
    userId: number,
    payload: AdminUserResetPasswordPayload,
  ): Promise<{ ok: boolean; message: string }> {
    return post<{ ok: boolean; message: string }>(`/auth/users/${userId}/reset-password`, payload)
  },
}

export const auditApi = {
  listLogs(params?: {
    user_name?: string
    action?: string
    category?: string
    tenant_id?: number
    page?: number
    page_size?: number
  }): Promise<AuditLogListResponse> {
    return get<AuditLogListResponse>('/audit/logs', { params })
  },
  async exportCsv(params?: {
    user_name?: string
    action?: string
    category?: string
    tenant_id?: number
    date_from?: string
    date_to?: string
  }): Promise<string> {
    try {
      const response = await http.get<Blob>('/audit/export.csv', {
        params,
        responseType: 'blob',
      })
      const cd = response.headers['content-disposition'] as string | undefined
      const filename = parseContentDisposition(cd, '审计日志.csv')
      downloadBlob(response.data, filename)
      return filename
    } catch (err: unknown) {
      const detail = await extractBlobErrorDetail(err, '导出安全审计日志 CSV 失败')
      throw new Error(detail)
    }
  },
  listTrafficLogs(params?: {
    method?: string
    path_prefix?: string
    status_code?: number
    tenant_id?: number
    date_from?: string
    date_to?: string
    page?: number
    page_size?: number
  }): Promise<TrafficLogListResponse> {
    return get<TrafficLogListResponse>('/audit/traffic-logs', { params })
  },
  async exportTrafficCsv(params?: {
    method?: string
    path_prefix?: string
    status_code?: number
    tenant_id?: number
    date_from?: string
    date_to?: string
  }): Promise<string> {
    try {
      const response = await http.get<Blob>('/audit/traffic-export.csv', {
        params,
        responseType: 'blob',
      })
      const cd = response.headers['content-disposition'] as string | undefined
      const filename = parseContentDisposition(cd, '流量日志.csv')
      downloadBlob(response.data, filename)
      return filename
    } catch (err: unknown) {
      const detail = await extractBlobErrorDetail(err, '导出 API 流量日志 CSV 失败')
      throw new Error(detail)
    }
  },
}

export const platformApi = {
  getBranding(): Promise<PlatformBranding> {
    return get<PlatformBranding>('/platform/branding')
  },
  updateBranding(payload: PlatformBrandingUpdatePayload): Promise<PlatformBranding> {
    return put<PlatformBranding>('/platform/branding', payload)
  },
  uploadLogo(file: File): Promise<PlatformBranding> {
    const formData = new FormData()
    formData.append('file', file)
    return post<PlatformBranding>('/platform/branding/logo', formData)
  },
  getSecurityPolicy(): Promise<SecurityPolicy> {
    return get<SecurityPolicy>('/platform/security-policy')
  },
  updateSecurityPolicy(payload: SecurityPolicyUpdatePayload): Promise<SecurityPolicy> {
    return put<SecurityPolicy>('/platform/security-policy', payload)
  },
  getLlmUsageSummary(params?: LlmUsageQueryParams): Promise<LlmUsageSummaryOut> {
    return get<LlmUsageSummaryOut>('/platform/llm-usage/summary', { params })
  },
  getLlmUsageLogs(params?: LlmUsageQueryParams): Promise<LlmUsageLogListOut> {
    return get<LlmUsageLogListOut>('/platform/llm-usage/logs', { params })
  },
  getLlmPricing(): Promise<ModelPricingListOut> {
    return get<ModelPricingListOut>('/platform/llm-usage/pricing')
  },
  upsertLlmPricing(payload: ModelPricingUpsertPayload): Promise<ModelPricingUpsertOut> {
    return put<ModelPricingUpsertOut>('/platform/llm-usage/pricing', payload)
  },
  deleteLlmPricing(modelName: string): Promise<ModelPricingDeleteOut> {
    const encodedPath = modelName.split('/').map(encodeURIComponent).join('/')
    return del<ModelPricingDeleteOut>(`/platform/llm-usage/pricing/${encodedPath}`)
  },
  async exportLlmUsageCsv(params?: LlmUsageQueryParams): Promise<string> {
    try {
      const response = await http.get<Blob>('/platform/llm-usage/export', {
        params,
        responseType: 'blob',
      })
      const cd = response.headers['content-disposition'] as string | undefined
      const filename = parseContentDisposition(cd, 'llm_usage_logs.csv')
      downloadBlob(response.data, filename)
      return filename
    } catch (err: unknown) {
      const detail = await extractBlobErrorDetail(err, '导出模型用量明细 CSV 失败')
      throw new Error(detail)
    }
  },
}

export const notificationApi = {
  list(params?: {
    category?: string
    unread_only?: boolean
    page?: number
    page_size?: number
  }): Promise<NotificationListResponse> {
    return get<NotificationListResponse>('/notifications', { params })
  },
  markRead(notificationId: string): Promise<NotificationItem> {
    return post<NotificationItem>(`/notifications/${encodeURIComponent(notificationId)}/read`)
  },
  markAllRead(category?: string): Promise<{ updated: number; unread_count: number }> {
    return post<{ updated: number; unread_count: number }>(
      '/notifications/read-all',
      category ? { category } : {},
    )
  },
}

export const dictionaryApi = {
  summary(): Promise<DictionarySummary> {
    return get<DictionarySummary>('/dictionaries/summary')
  },
  list(params?: { dict_type?: string; include_disabled?: boolean }): Promise<DictionaryItem[]> {
    return get<DictionaryItem[]>('/dictionaries', { params })
  },
  create(payload: DictionaryCreatePayload): Promise<DictionaryItem> {
    return post<DictionaryItem>('/dictionaries', payload)
  },
  update(dictId: string, payload: DictionaryUpdatePayload): Promise<DictionaryItem> {
    return put<DictionaryItem>(`/dictionaries/${encodeURIComponent(dictId)}`, payload)
  },
  toggle(dictId: string): Promise<DictionaryItem> {
    return post<DictionaryItem>(`/dictionaries/${encodeURIComponent(dictId)}/toggle`)
  },
  coreDetail(kind: CoreDictionaryKind): Promise<CoreDictionaryDetailOut> {
    return get<CoreDictionaryDetailOut>(`/dictionaries/core/${encodeURIComponent(kind)}`)
  },
}

export const searchApi = {
  search(params: {
    q: string
    category?: string
    policy_status?: string
    sort_by?: string
    page?: number
    page_size?: number
  }): Promise<SearchResponse> {
    return get<SearchResponse>('/search', { params })
  },
}

export const modelConfigApi = {
  getMyConfig(): Promise<UserModelConfigOut> {
    return get<UserModelConfigOut>('/model-config/my')
  },
  saveMyConfig(payload: UserModelConfigSavePayload): Promise<UserModelConfigOut> {
    return put<UserModelConfigOut>('/model-config/my', payload)
  },
  deleteMyConfig(): Promise<{ ok: boolean; configured?: boolean; message: string }> {
    return del<{ ok: boolean; configured?: boolean; message: string }>('/model-config/my')
  },
  testConnection(payload: UserModelConfigTestPayload): Promise<UserModelConfigTestResult> {
    return post<UserModelConfigTestResult>('/model-config/test', payload)
  },
}

export const systemApi = {
  healthReady(): Promise<HealthReadyResponse> {
    return get<HealthReadyResponse>('/health/ready')
  },
  manifest(): Promise<AgentManifest> {
    return get<AgentManifest>('/agent/manifest')
  },
}

export const enterpriseApi = {
  facets(): Promise<EnterpriseFacets> {
    return get<EnterpriseFacets>('/enterprises/facets')
  },
  list(includeArchived = false): Promise<EnterpriseListResponse> {
    return get<EnterpriseListResponse>('/enterprises', {
      params: includeArchived ? { include_archived: true } : undefined,
    })
  },
  get(enterpriseId: number): Promise<EnterpriseItem> {
    return get<EnterpriseItem>(`/enterprises/${enterpriseId}`)
  },
  create(payload: EnterpriseCreatePayload): Promise<EnterpriseItem> {
    return post<EnterpriseItem>('/enterprises', payload)
  },
  update(enterpriseId: number, payload: EnterpriseUpdatePayload): Promise<EnterpriseItem> {
    return patch<EnterpriseItem>(`/enterprises/${enterpriseId}`, payload)
  },
  activate(enterpriseId: number): Promise<EnterpriseItem> {
    return post<EnterpriseItem>(`/enterprises/${enterpriseId}/activate`)
  },
  archive(enterpriseId: number): Promise<EnterpriseItem> {
    return post<EnterpriseItem>(`/enterprises/${enterpriseId}/archive`)
  },
  smartIntake(payload: SmartIntakePayload): Promise<SmartIntakeResponse> {
    return post<SmartIntakeResponse>('/enterprises/smart-intake', payload, { timeout: 60000 })
  },
  smartIntakeUpload(formData: FormData): Promise<SmartIntakeResponse> {
    return post<SmartIntakeResponse>('/enterprises/smart-intake/upload', formData, { timeout: 120000 })
  },
  confirmProfile(enterpriseId: number, payload: ProfileConfirmPayload): Promise<EnterpriseItem> {
    return post<EnterpriseItem>(`/enterprises/${enterpriseId}/profile/confirm`, payload)
  },
}

export const profileApi = {
  getActive(): Promise<EnterpriseItem> {
    return get<EnterpriseItem>('/profiles/active')
  },
}

export const matchApi = {
  query(params?: {
    profile_id?: number
    as_of?: string
    include_closed?: boolean
    tier?: string
    keyword?: string
  }): Promise<MatchResponse> {
    return get<MatchResponse>('/matches', { params })
  },
  refresh(payload?: {
    profile_id?: number
    as_of?: string
    include_closed?: boolean
  }): Promise<MatchResponse> {
    return post<MatchResponse>('/matches/refresh', payload || {})
  },
  summary(asOf?: string): Promise<MatchSummaryResponse> {
    return get<MatchSummaryResponse>('/matches/summary', {
      params: asOf ? { as_of: asOf } : undefined,
    })
  },
  async exportBatch(payload: MatchExportPayload): Promise<{ count: number; filename: string }> {
    const fmt = payload.format || 'docx'
    const fallbackName = `policy_matches_${payload.as_of || 'export'}.${fmt}`
    try {
      const response = await http.post<Blob>('/matches/export', payload, {
        responseType: 'blob',
        timeout: 60000,
      })
      const cdHeader = (response.headers?.['content-disposition'] as string | undefined) || null
      const filename = parseContentDisposition(cdHeader, fallbackName)
      downloadBlob(response.data, filename)
      const rawCount = response.headers?.['x-export-count']
      const parsedCount = Number.parseInt(String(rawCount ?? ''), 10)
      return {
        count: Number.isFinite(parsedCount) && parsedCount >= 0 ? parsedCount : 0,
        filename,
      }
    } catch (err) {
      const msg = await extractBlobErrorDetail(err, '批量导出有效政策失败')
      throw new Error(msg)
    }
  },
}

export const policyApi = {
  detail(policyId: string): Promise<PolicyDetailResponse> {
    return get<PolicyDetailResponse>(`/policies/${encodeURIComponent(policyId)}`)
  },
  getInterpretation(policyId: string, profileId?: number): Promise<InterpretationResponse> {
    return get<InterpretationResponse>(`/policies/${encodeURIComponent(policyId)}/interpretation`, {
      params: profileId !== undefined ? { profile_id: profileId } : undefined,
    })
  },
  generateInterpretation(policyId: string, profileId?: number): Promise<InterpretationResponse> {
    return post<InterpretationResponse>(
      `/policies/${encodeURIComponent(policyId)}/interpretation/generate`,
      profileId !== undefined ? { profile_id: profileId } : {},
      { timeout: 120000 },
    )
  },
}

export const reviewApi = {
  list(params?: {
    status?: string
    review_type?: string
    policy_id?: string
  }): Promise<ReviewListResponse> {
    return get<ReviewListResponse>('/reviews', { params })
  },
  detail(reviewIdOrCode: string | number): Promise<ReviewTaskDetail> {
    return get<ReviewTaskDetail>(`/reviews/${encodeURIComponent(String(reviewIdOrCode))}`)
  },
  decide(reviewIdOrCode: string | number, payload: ReviewDecisionPayload): Promise<ReviewDecisionResponse> {
    return post<ReviewDecisionResponse>(
      `/reviews/${encodeURIComponent(String(reviewIdOrCode))}/decision`,
      payload,
    )
  },
}

export const selfCheckApi = {
  get(policyId: string, profileId?: number): Promise<SelfCheckResponse> {
    return get<SelfCheckResponse>(`/policies/${encodeURIComponent(policyId)}/self-check`, {
      params: profileId !== undefined ? { profile_id: profileId } : undefined,
    })
  },
  submit(policyId: string, payload: SelfCheckSubmitPayload): Promise<SelfCheckResponse> {
    return post<SelfCheckResponse>(`/policies/${encodeURIComponent(policyId)}/self-check`, payload)
  },
}

export const qaApi = {
  policies(): Promise<QaPolicyOption[]> {
    return get<QaPolicyOption[]>('/qa/policies')
  },
  listSessions(q?: string): Promise<QaSessionListResponse> {
    return get<QaSessionListResponse>('/qa/sessions', {
      params: q && q.trim() ? { q: q.trim() } : undefined,
    })
  },
  createSession(payload: QaSessionCreatePayload = {}): Promise<QaSessionItem> {
    return post<QaSessionItem>('/qa/sessions', payload)
  },
  updateSession(sessionId: number, payload: QaSessionUpdatePayload): Promise<QaSessionItem> {
    return patch<QaSessionItem>(`/qa/sessions/${sessionId}`, payload)
  },
  deleteSession(sessionId: number): Promise<QaSessionDeleteResponse> {
    return del<QaSessionDeleteResponse>(`/qa/sessions/${sessionId}`)
  },
  ask(payload: QaAskPayload): Promise<QaRecordItem> {
    return post<QaRecordItem>('/qa/ask', payload, { timeout: 120000 })
  },
  askStream(
    payload: QaAskPayload,
    handlers: {
      onMeta?: (meta: QaStreamMetaEvent) => void
      onStep?: (step: QaReactStep) => void
      onDelta?: (delta: QaStreamDeltaEvent) => void
      onDone?: (record: QaRecordItem) => void
      onError?: (err: SseErrorInfo) => void
      signal?: AbortSignal
    },
  ): () => void {
    let finished = false
    return postSseStream('/api/qa/ask/stream', payload, {
      signal: handlers.signal,
      onEvent: (eventName, data) => {
        if (eventName === 'meta' && data && typeof data === 'object') {
          handlers.onMeta?.(data as QaStreamMetaEvent)
        } else if (eventName === 'step' && data && typeof data === 'object') {
          handlers.onStep?.(data as QaReactStep)
        } else if (eventName === 'delta' && data && typeof data === 'object') {
          handlers.onDelta?.(data as QaStreamDeltaEvent)
        } else if (eventName === 'done' && data && typeof data === 'object') {
          finished = true
          handlers.onDone?.(data as QaRecordItem)
        } else if (eventName === 'error' && data && typeof data === 'object') {
          finished = true
          const obj = data as { code?: string; message?: string }
          handlers.onError?.({
            code: obj.code,
            message: obj.message || '流式回答中断，请重试',
          })
        }
      },
      onError: (err) => {
        finished = true
        handlers.onError?.(err)
      },
      onClose: () => {
        if (!finished) {
          handlers.onError?.({
            code: 'stream_incomplete',
            message: '回答流提前结束，未收到完整核验结果，请重试',
          })
        }
      },
    })
  },
  records(params?: {
    policy_id?: string
    session_id?: number
    profile_id?: number
    question_type?: string
    refused?: boolean
  }): Promise<QaRecordListResponse> {
    return get<QaRecordListResponse>('/qa/records', { params })
  },
  record(recordId: number): Promise<QaRecordItem> {
    return get<QaRecordItem>(`/qa/records/${recordId}`)
  },
  deleteRecord(recordId: number): Promise<QaRecordDeleteResponse> {
    return del<QaRecordDeleteResponse>(`/qa/records/${recordId}`)
  },
  clearSession(policyId?: string | null, sessionId?: number | null): Promise<QaSessionClearResponse> {
    const params: Record<string, string | number> = {}
    if (sessionId !== undefined && sessionId !== null) params.session_id = sessionId
    if (policyId) params.policy_id = policyId
    return del<QaSessionClearResponse>('/qa/sessions', {
      params: Object.keys(params).length ? params : undefined,
    })
  },
  uploadAttachments(
    files: File[],
    policyId?: string | null,
    sessionId?: number | null,
  ): Promise<QaAttachmentItem[]> {
    const formData = new FormData()
    for (const f of files) {
      formData.append('files', f)
    }
    if (policyId) {
      formData.append('policy_id', policyId)
    }
    if (sessionId !== undefined && sessionId !== null) {
      formData.append('session_id', String(sessionId))
    }
    return post<QaAttachmentItem[]>('/qa/attachments', formData, { timeout: 120000 })
  },
  listAttachments(policyId?: string | null, sessionId?: number | null): Promise<QaAttachmentItem[]> {
    const params: Record<string, string | number> = {}
    if (sessionId !== undefined && sessionId !== null) params.session_id = sessionId
    else if (policyId) params.policy_id = policyId
    return get<QaAttachmentItem[]>('/qa/attachments', {
      params: Object.keys(params).length ? params : undefined,
    })
  },
  deleteAttachment(attachmentId: number): Promise<QaAttachmentDeleteResponse> {
    return del<QaAttachmentDeleteResponse>(`/qa/attachments/${attachmentId}`)
  },
}

export const watchlistApi = {
  list(params?: {
    status?: string
    keyword?: string
    profile_id?: number
  }): Promise<WatchlistListResponse> {
    return get<WatchlistListResponse>('/watchlist', { params })
  },
  changes(profileId?: number): Promise<WatchlistChangesListResponse> {
    return get<WatchlistChangesListResponse>('/watchlist/changes', {
      params: profileId !== undefined ? { profile_id: profileId } : undefined,
    })
  },
  claim(payload: WatchlistClaimPayload): Promise<WatchlistItem> {
    return post<WatchlistItem>('/watchlist', payload)
  },
  update(itemId: number, payload: WatchlistUpdatePayload): Promise<WatchlistItem> {
    return patch<WatchlistItem>(`/watchlist/${itemId}`, payload)
  },
  history(itemId: number): Promise<WatchlistHistoryResponse> {
    return get<WatchlistHistoryResponse>(`/watchlist/${itemId}/history`)
  },
  remove(itemId: number): Promise<WatchlistDeleteResponse> {
    return del<WatchlistDeleteResponse>(`/watchlist/${itemId}`)
  },
}

export const policyDiff = {
  get(policyId: string, compareTo?: string | null): Promise<PolicyDiffResponse> {
    return get<PolicyDiffResponse>(`/policies/${encodeURIComponent(policyId)}/diff`, {
      params: compareTo ? { compare_to: compareTo } : undefined,
    })
  },
}

export const calendarApi = {
  list(params?: {
    as_of?: string
    month?: string
    obligation_type?: string
    remind_level?: string
    status?: string
    profile_id?: number
  }): Promise<CalendarListResponse> {
    return get<CalendarListResponse>('/calendar', { params })
  },
  sync(payload?: { profile_id?: number; as_of?: string }): Promise<CalendarSyncResponse> {
    return post<CalendarSyncResponse>('/calendar/sync', payload || {})
  },
  updateObligation(
    obligationId: number,
    payload: CalendarObligationUpdatePayload,
  ): Promise<CalendarObligationItem> {
    return patch<CalendarObligationItem>(`/calendar/obligations/${obligationId}`, payload)
  },
}

export const policyLibraryApi = {
  list(params?: {
    page?: number
    page_size?: number
    keyword?: string
    region_code?: string
    industry_code?: string
    policy_type?: string
    status?: string
    content_status?: string
    source_id?: string
    sort?: 'published_desc' | 'deadline_asc' | 'updated_desc'
  }): Promise<PolicyListResponse> {
    return get<PolicyListResponse>('/policies', { params })
  },
  facets(): Promise<PolicyFacetsResponse> {
    return get<PolicyFacetsResponse>('/policies/facets')
  },
  versions(policyId: string): Promise<PolicyVersionsResponse> {
    return get<PolicyVersionsResponse>(`/policies/${encodeURIComponent(policyId)}/versions`)
  },
  importFile(formData: FormData): Promise<PolicyImportResult> {
    return post<PolicyImportResult>('/policies/import', formData, { timeout: 60000 })
  },
  importText(payload: {
    title: string
    source_id: string
    region_code: string
    policy_type: string
    raw_text: string
    industry_codes?: string[]
    issuer?: string | null
    document_no?: string | null
    published_at?: string | null
    effective_from?: string | null
    effective_to?: string | null
    deadline?: string | null
    status?: string
    source_url?: string | null
    revision_of?: string | null
    supersedes?: string | null
  }): Promise<PolicyImportResult> {
    return post<PolicyImportResult>('/policies/import', payload, { timeout: 60000 })
  },
  updateStatus(
    policyId: string,
    payload: {
      status?: string
      revision_of?: string | null
      supersedes?: string | null
      effective_to?: string | null
      deadline?: string | null
    },
  ): Promise<PolicyListItem> {
    return patch<PolicyListItem>(`/policies/${encodeURIComponent(policyId)}/status`, payload)
  },
  fetchUrl(payload: {
    url: string
    source_id?: string | null
    region_code?: string | null
    policy_type?: string | null
  }): Promise<PolicyFetchUrlResponse> {
    return post<PolicyFetchUrlResponse>('/policies/fetch-url', payload, { timeout: 30000 })
  },
  importUrl(payload: PolicyImportUrlPayload): Promise<PolicyImportResult> {
    return post<PolicyImportResult>('/policies/import-url', payload, { timeout: 60000 })
  },
  backfillUrl(policyId: string, sourceUrl?: string | null): Promise<PolicyBackfillUrlResponse> {
    return post<PolicyBackfillUrlResponse>(
      `/policies/${encodeURIComponent(policyId)}/backfill-url`,
      sourceUrl ? { source_url: sourceUrl } : {},
      { timeout: 60000 },
    )
  },
  backfillFile(policyId: string, formData: FormData): Promise<PolicyImportResult> {
    return post<PolicyImportResult>(
      `/policies/${encodeURIComponent(policyId)}/backfill-file`,
      formData,
      { timeout: 60000 },
    )
  },
  backfillText(
    policyId: string,
    payload: { raw_text: string; source_url?: string | null },
  ): Promise<PolicyImportResult> {
    return post<PolicyImportResult>(
      `/policies/${encodeURIComponent(policyId)}/backfill-file`,
      payload,
      { timeout: 60000 },
    )
  },
  backfillBatch(payload?: { policy_ids?: string[]; limit?: number }): Promise<PolicyBackfillBatchResponse> {
    return post<PolicyBackfillBatchResponse>('/policies/backfill-link-only-batch', payload || {}, {
      timeout: 300000,
    })
  },
  checkUpdate(policyId: string): Promise<PolicyUpdateCheckResponse> {
    return post<PolicyUpdateCheckResponse>(
      `/policies/${encodeURIComponent(policyId)}/check-update`,
      {},
      { timeout: 60000 },
    )
  },
  checkUpdatesBatch(payload?: { policy_ids?: string[]; limit?: number }): Promise<PolicyUpdateBatchResponse> {
    return post<PolicyUpdateBatchResponse>('/policies/check-updates-batch', payload || {}, {
      timeout: 300000,
    })
  },
}

export const sourceApi = {
  list(params?: {
    level?: string
    status?: string
    origin?: string
    keyword?: string
  }): Promise<PolicySourceListResponse> {
    return get<PolicySourceListResponse>('/sources', { params })
  },
  create(payload: PolicySourceCreatePayload): Promise<PolicySourceItem> {
    return post<PolicySourceItem>('/sources', payload)
  },
  update(sourceId: string, payload: Partial<PolicySourceCreatePayload>): Promise<PolicySourceItem> {
    return patch<PolicySourceItem>(`/sources/${encodeURIComponent(sourceId)}`, payload)
  },
  check(sourceId: string): Promise<PolicySourceCheckResponse> {
    return post<PolicySourceCheckResponse>(`/sources/${encodeURIComponent(sourceId)}/check`, {}, { timeout: 25000 })
  },
  discoveryChannels(): Promise<DiscoveryChannelListResponse> {
    return get<DiscoveryChannelListResponse>('/sources/discovery/channels')
  },
  runPatrol(payload?: {
    channel_ids?: string[]
    limit_per_channel?: number
  }): Promise<DiscoveryPatrolResponse> {
    return post<DiscoveryPatrolResponse>('/sources/discovery/patrol', payload || {}, { timeout: 300000 })
  },
  discoveryRuns(limit = 20): Promise<DiscoveryRunListResponse> {
    return get<DiscoveryRunListResponse>('/sources/discovery/runs', { params: { limit } })
  },
  discoveryCandidates(params?: {
    status?: string
    region_code?: string
    discovery_mode?: string
    verification_status?: string
    dup_status?: string
    page?: number
    page_size?: number
  }): Promise<DiscoveryCandidateListResponse> {
    return get<DiscoveryCandidateListResponse>('/sources/discovery/candidates', { params })
  },
  batchImportCandidates(items: DiscoveryBatchImportItemPayload[]): Promise<DiscoveryBatchImportResponse> {
    return post<DiscoveryBatchImportResponse>('/sources/discovery/candidates/batch-import', { items }, { timeout: 60000 })
  },
  clearAiCandidates(): Promise<DiscoveryClearAiResponse> {
    return post<DiscoveryClearAiResponse>('/sources/discovery/candidates/clear-ai', {})
  },
  batchIgnoreCandidates(
    candidateIds: string[],
    status: 'ignored' | 'rejected' = 'ignored',
  ): Promise<DiscoveryBatchIgnoreResponse> {
    return post<DiscoveryBatchIgnoreResponse>('/sources/discovery/candidates/batch-ignore', {
      candidate_ids: candidateIds,
      status,
    })
  },
  restoreCandidate(candidateId: string): Promise<DiscoveryRestoreResponse> {
    return post<DiscoveryRestoreResponse>(
      `/sources/discovery/candidates/${encodeURIComponent(candidateId)}/restore`,
      {},
    )
  },
  batchRestoreCandidates(candidateIds: string[]): Promise<DiscoveryBatchRestoreResponse> {
    return post<DiscoveryBatchRestoreResponse>('/sources/discovery/candidates/batch-restore', {
      candidate_ids: candidateIds,
    })
  },
  aiSearch(payload: DiscoveryAiSearchPayload): Promise<DiscoveryAiSearchResponse> {
    return post<DiscoveryAiSearchResponse>('/sources/discovery/ai-search', payload, { timeout: 300000 })
  },
  ignoreCandidate(candidateId: string, status: 'ignored' | 'rejected' = 'ignored'): Promise<DiscoveryCandidateItem> {
    return post<DiscoveryCandidateItem>(
      `/sources/discovery/candidates/${encodeURIComponent(candidateId)}/ignore`,
      { status },
    )
  },
}

export const handoutApi = {
  available(profileId?: number): Promise<HandoutAvailableListResponse> {
    return get<HandoutAvailableListResponse>('/handout/available', {
      params: profileId !== undefined ? { profile_id: profileId } : undefined,
    })
  },
  get(policyId: string, profileId?: number): Promise<HandoutResponse> {
    return get<HandoutResponse>(`/policies/${encodeURIComponent(policyId)}/handout`, {
      params: profileId !== undefined ? { profile_id: profileId } : undefined,
    })
  },
  batch(payload: HandoutBatchPayload): Promise<HandoutBatchResponse> {
    return post<HandoutBatchResponse>('/handout/batch', payload, { timeout: 60000 })
  },
}
