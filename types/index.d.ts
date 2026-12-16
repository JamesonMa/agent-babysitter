export type PanelSession = {
  id: string
  name: string
  provider: string
  status: string
  mode: string | null
  model: string | null
  tier?: string | null
  backend?: string | null
  director?: string | null
  cwd: string
  updated_at: string
  finished_at?: string | null
  acknowledged?: boolean
  turns: number
  exit_code: number | null
  last_message: string
  error: string | null
  pending_approval_id: string | null
}

export type PanelApproval = {
  approval_id: string
  session_id: string
  action_type: string
  status: string
  reason: string
  summary: string
  prompt: string
  provider: string | null
  cwd: string | null
  created_at: string
  decided_at: string | null
  note: string | null
  auto_denied: boolean
}

export type PanelState = {
  sessions: PanelSession[]
  approvals: PanelApproval[]
  counts: Record<string, number>
  activeSlots: number
  maxConcurrent: number
  connected: boolean
  error: string | null
  actionError?: string | null
  fetchedAt: number
}

declare module 'claude-code' {
  interface PluginState {
    'agent-babysitter': { panel: Shaped<PanelState> }
  }
}
