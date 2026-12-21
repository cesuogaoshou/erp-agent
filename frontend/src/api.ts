import type { Role } from './domain'
import { shallowRef } from 'vue'

export interface Actor { id: string; role: Role }

const tokenKey = 'procurement-account-token'
export const accountToken = shallowRef(sessionStorage.getItem(tokenKey))
let demoMode = false

export function setDemoMode(enabled: boolean) {
  demoMode = enabled
}

export function setAccountToken(token: string | null) {
  if (token === null) sessionStorage.removeItem(tokenKey)
  else sessionStorage.setItem(tokenKey, token)
  accountToken.value = token
}

export class ApiError extends Error {
  constructor(public status: number, public code: string | undefined, message: string) {
    super(message)
  }
}

export async function request<T>(role: Role | null, path: string, body?: unknown): Promise<T> {
  const token = demoMode ? (role && `campus-${role}`) : accountToken.value
  let response: Response
  try {
    response = await fetch(`/api${path}`, {
      method: body === undefined ? 'GET' : 'POST',
      headers: {
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: 'no-store',
    })
  } catch {
    throw new Error('连接失败，请检查服务后刷新。')
  }
  const data = await response.json().catch(() => null)
  if (!response.ok || data === null) {
    if (!demoMode && response.status === 401 && token && token === accountToken.value && path !== '/auth/login') {
      setAccountToken(null)
    }
    const detail = data?.detail
    const message = typeof detail?.message === 'string' ? detail.message
      : response.status === 422 ? '请检查输入的金额、数量、日期和报价依据。'
      : `采购服务暂不可用（${response.status}）。`
    throw new ApiError(response.status, detail?.code, message)
  }
  return data
}
