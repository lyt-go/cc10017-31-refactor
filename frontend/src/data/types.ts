/** 纯前端数据层的公共类型：与全栈版后端返回的结构保持一致，换回后端时页面不用改。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  final_receipt?: HandoverReceipt | null
  [field: string]: unknown
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
  entry?: EntryRow | null
  receipt?: HandoverReceipt | null
  handover?: HandoverRecord | null
  completed?: boolean | null
  idempotent?: boolean
}

export type HandoverReceipt = {
  回执编号: string
  类型: string
  钻孔编号: string
  最后回次?: string
  回次?: string
  班报id: number
  交接编号: string
  交接状态: string
  交接完成: boolean
  审阅回执编号?: string | null
}

export type HandoverRecord = {
  交接编号: string
  钻孔编号: string
  最后回次: string
  班报id: number
  交接状态: string
  完成: boolean
  终孔回执: HandoverReceipt | null
  审阅回执: HandoverReceipt | null
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
