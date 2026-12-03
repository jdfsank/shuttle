export type HealthPart = { ok: boolean; message: string }
export type Health = { sdk: HealthPart; docker: HealthPart; github: HealthPart }

export type Repo = {
  id: string
  url: string
  branch: string
  commit: string
  name: string
}
export type GraphNode = {
  id: string
  label: string
  kind: string
  path: string
  line: number
}
export type GraphEdge = {
  source: string
  target: string
  kind: string
  confidence: string
  path: string
  line: number
  pattern?: string
  pattern_uncertain?: boolean
  request_method?: string
  django_group?: string
  django_order?: number
  reachable?: boolean
  declared_kind?: string
  http_method?: string
  shadowed_by?: { path: string; line: number }
}
export type Graph = { nodes: GraphNode[]; edges: GraphEdge[] }
export type VerificationEnvironment = {
  python_version?: '3.11' | '3.12'
  node_version?: '20' | '22'
  browser?: 'chromium' | 'firefox' | 'webkit'
  viewport?: 'desktop' | 'narrow'
  database?: 'sqlite' | 'postgres'
  flags?: Record<string, string>
}
type CheckStage = {
  status: string
  exit_code?: number | null
  log?: string
}
export type Check = {
  name: string
  profile: string
  strategy: string
  command: string
  setup_command?: string
  timeout_seconds?: number
  acceptance: number[]
  environment?: VerificationEnvironment
  baseline_files?: string[]
  exit_code?: number | null
  verification?: {
    candidate: CheckStage
    baseline: CheckStage | null
    restored_files: string[]
  }
  status: 'passed' | 'failed' | 'not_run' | 'blocked' | string
  log: string
  artifacts?: { name: string; url: string }[]
}
export type Finding = {
  severity: string
  path: string
  line: number
  message: string
}
export type Round = {
  round: number
  candidate: string
  summary: string
  review: { findings: Finding[] }
  checks: Check[]
}
export type Goal = {
  goal: string
  acceptance: string[]
  non_goals?: string[]
  clarifications?: { question: string; answer: string }[]
}
export type Plan = {
  scope: string[]
  constraints: string[]
  checks: Omit<Check, 'status' | 'log' | 'artifacts' | 'exit_code' | 'verification'>[]
}
export type TaskStatus =
  | 'aligning_goal'
  | 'awaiting_goal'
  | 'aligning_plan'
  | 'awaiting_plan'
  | 'running'
  | 'ready'
  | 'blocked'
  | 'publishing'
  | 'published'
  | string
export type Task = {
  id: string
  repo_id: string
  request: string
  status: TaskStatus
  version: number
  goal?: Goal
  plan?: Plan
  history: Round[]
  diff?: string
  error?: string
  pr_url?: string
  node_id?: string
  base?: string
  candidate?: string
  publish_reconfirmation?: {
    reason: 'base_advanced' | string
    previous_base: string
    base: string
    validated_round: number
  }
  approvals?: { kind: 'goal' | 'plan' | string }[]
}
export type TaskPage = {
  items: Task[]
  total: number
  page: number
  page_size: number
}
