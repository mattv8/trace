import type { ScopeWindow } from './scopeMath'

export const CHART_LEFT = 62
export const CHART_RIGHT = 10
export const LANE_TOP = 12
export const LANE_HEIGHT = 98
export const LANE_PITCH = 110
const AXIS_HEIGHT = 26
export const NARROW = 460
export const plotColumns = (width: number) => Math.max(1, Math.round(width - CHART_LEFT - CHART_RIGHT))
export const chartHeight = (lanes: number) => lanes * LANE_PITCH + AXIS_HEIGHT
export type ScopeLimit = { trace: string; value: number }
export type ScopeView = { window: ScopeWindow; whole: ScopeWindow; shortest: number; isZoomed: boolean }
