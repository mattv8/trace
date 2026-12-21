export interface Component { ref: string; value: string; footprint: string; mpn?: string; x: number; y: number; rotation: number; pins: Record<string, string> }
export interface Finding { severity: 'error' | 'warning' | 'info'; code: string; message: string; ref?: string }
export interface Job { id: string; revision: string; kind: string; status: 'queued' | 'running' | 'ready' | 'partial' | 'failed'; findings: Finding[]; files: string[] }
export interface Project { name: string; revision: string; design: { name: string; width: number; height: number; layers: number; components: Component[]; constraints?: Record<string, unknown>; notes?: string[] }; findings: Finding[]; history: string[]; jobs: Job[] }
export interface ProjectSummary { name: string; revision: string }
