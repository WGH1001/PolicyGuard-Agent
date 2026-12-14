import http, { del, get, patch, post, put } from './http'
import { downloadBlob, extractBlobErrorDetail, parseContentDisposition } from './download'
import type {
  AdminUserCreatePayload,
  AdminUserOut,
  AdminUserResetPasswordPayload,
  AdminUserUpdatePayload,
  AgentManifest,
  AuditLogListResponse,
  ChangePasswordRequest,
  ChangePasswordResponse,
  EnterpriseCreatePayload,
  EnterpriseFacets,
  EnterpriseItem,
  EnterpriseListResponse,
  EnterpriseUpdatePayload,
  HealthReadyResponse,
  LoginResponse,
  MatchResponse,
  MatchSummaryResponse,
  MeResponse,
  ProfileConfirmPayload,
  SmartIntakePayload,
  SmartIntakeResponse,
  TenantCreatePayload,
  TenantOption,
  TenantOut,
  TenantUpdatePayload,
  UserModelConfigOut,
  UserModelConfigSavePayload,
  UserModelConfigTestPayload,
  UserModelConfigTestResult,
} from './types'

export const authApi = {
  login(username: string, password: string): Promise<LoginResponse> {
    return post<LoginResponse>('/auth/login', { username, password })
  },
  me(): Promise<MeResponse> {
    return get<MeResponse>('/auth/me')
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
    tenant_id?: number
    page?: number
    page_size?: number
  }): Promise<AuditLogListResponse> {
    return get<AuditLogListResponse>('/audit/logs', { params })
  },
  async exportCsv(params?: {
    user_name?: string
    action?: string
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
    return post<SmartIntakeResponse>('/enterprises/smart-intake', payload)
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
}
