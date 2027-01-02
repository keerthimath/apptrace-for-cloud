// The data the Python side writes (src/dashboard_data.py) and the server returns from /api/data/<kind>.

export type Level = 'bad' | 'warn' | 'info';
export type Finding = [Level, string];
export type ConfigRow = [string, string, Level | null | string];
export type Evidence = [string, string, ...unknown[]];

export interface Resource {
  id: string;
  name: string;
  display?: string;
  type: string;
  category: string;
  env: string;
  rg: string;
  location: string;
  kind?: string;
  sku?: string | null;
  state?: string | null;
  created?: string;
  changed?: string;
  tags: Record<string, string>;
  roles?: { resource: number; group: number; subscription: number } | null;
  config: ConfigRow[];
  findings: Finding[];
  evidence?: Evidence[];
  link?: string;
  parent?: string;
  search?: string;
  external?: boolean;
  fromBilling?: boolean;
  isNew?: boolean;
  joinedApp?: boolean;
  newFindings?: string[];
  openUrl?: string | null;
  openLabel?: string;
}

export interface ResourceList {
  resources: Resource[];
  defaultGroup: string;
  groupOptions: { key: string; label: string }[];
  defaultCollapsed: string[];
  hasPrevious: boolean;
  benchmark: Record<string, string>;
  benchmarkUrls: Record<string, string>;
}

export interface Changes {
  previous: string;
  previousTime: string | null;
  groups: { kind: 'add' | 'fix' | 'res'; label: string; items: string[] }[];
}

export interface Selection {
  chain: { title: string; values: string[] }[];
  plus: { title: string; values: string[] }[];
}

export interface Docs {
  state: 'notScanned' | 'error' | 'scanned';
  message?: string;
  site?: string;
  scannedAt?: string;
  pageCount?: number;
  problems?: string[];
  added?: { count: number; label: string }[];
  pages?: { title: string; url?: string; detail: string }[];
  undocumented?: { count: number; of: number; names: { name: string; times: number }[] } | null;
}

export interface Repos {
  state: 'none' | 'notScanned' | 'scanned';
  message?: string;
  added?: { count: number; label: string }[];
  repositories?: { repo: string; detail: string }[];
}

export interface MapNode {
  id: string;
  name: string;
  type: string;
  kind: string;
  category: string;
  env: string;
  rg: string;
  lane: string;
  bad: number;
  warn: number;
  external: boolean;
  virtual?: boolean;
  evidence: Evidence[];
  config: ConfigRow[];
  findings: Finding[];
  openUrl?: string | null;
}

export interface MapEdge {
  from: string;
  to: string;
  kind: string;
  label: string;
  guess: boolean;
  cross?: string;
}

export interface CrossLink {
  edge: number;
  from: string;
  to: string;
  fromEnv: string;
  toEnv: string;
  label: string;
  severity: Level;
}

export interface MapData {
  nodes: Record<string, MapNode>;
  edges: MapEdge[];
  views: Record<string, { own: number; nodes: string[]; edges: number[]; tray: string[]; positions: Record<string, [number, number]> }>;
  lanes: string[];
  edgeKinds: [string, string][];
  cross: CrossLink[];
  envShort: Record<string, string>;
}

export interface Header {
  kind: string;
  organization: string;
  subscription: string;
  application: string;
  heading: string;
}

export interface Viewer {
  role: 'owner' | 'viewer' | 'person' | null;
  exports: boolean;
  hosted?: boolean; // the hosted server: its own tabs and menu
}

interface PageBase {
  version: number;
  generated: string;
  header: Header;
  audit: { folder: string; auditedAt: string | null };
  changes: Changes | null;
  list: ResourceList;
  viewer?: Viewer;
  access?: Access;
}

// Hosted mode: whose Azure access the report was made with, and until when it is kept.
export interface Access {
  by: string;
  made: string;
  expires: string;
  wholeSubscription: boolean;
  appSettings: boolean;
}

export interface AllData extends PageBase {
  kind: 'all';
  posture: { secureScore: number | null; policyResources: number | null };
}

export interface AppData extends PageBase {
  kind: 'app';
  selection: Selection | null;
  accessGaps: string[];
  docs: Docs | null;
  repos: Repos;
  map: MapData;
}

export type PageData = AllData | AppData;
