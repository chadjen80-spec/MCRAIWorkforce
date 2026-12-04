// Made-to-order restaurant mode: types and calls for /v1/cafe/mto. Every price and total shown comes from the server.

import { api } from "@/lib/api";

export interface MtoOption {
  id: string;
  group_id: string;
  name: string;
  aliases: string[];
  alias_notes: Record<string, string>;
  price_delta: string;
  is_default: boolean;
  available: boolean;
  sort: number;
}

export interface MtoGroup {
  id: string;
  name: string;
  multi: boolean;
  required: boolean;
  sort: number;
  options: MtoOption[];
}

export interface MtoItem {
  id: string;
  category_id: string;
  name: string;
  description: string;
  aliases: string[];
  price: string;
  available: boolean;
  orderable: boolean;
  sort: number;
  option_group_ids: string[];
}

export interface MtoMenu {
  categories: { id: string; name: string; sort: number; active: boolean }[];
  items: MtoItem[];
  groups: MtoGroup[];
}

export interface MtoLineOption {
  group: string;
  name: string;
  price: string;
  option_id: string;
  default: boolean;
}

export interface MtoCartLine {
  id: string;
  item_id: string;
  name: string;
  quantity: number;
  note: string;
  option_ids: string[];
  options: MtoLineOption[];
  unit_price: string | null;
  line_total: string | null;
  error: string | null;
}

export interface MtoPending {
  queue: { item_id: string; quantity: number; option_ids: string[]; note: string; group_id: string; choices?: { id: string; name: string; price_delta: string }[] }[];
}

export interface MtoCart {
  seat_id: string;
  seat_label: string;
  version: number;
  lines: MtoCartLine[];
  total: string;
  allergy: string;
  pending: MtoPending | null;
  problems: { line_id: string; code: string }[];
  /** Present only when the cart can be ordered as shown. Sent back by the Confirm button, never by Mira. */
  confirm_token: string | null;
}

export interface MtoOrderLine {
  item_id: string | null;
  name: string;
  unit_price: string;
  quantity: number;
  line_total: string;
  options: MtoLineOption[];
  note: string;
}

export interface MtoOrder {
  id: string;
  number: number;
  seat_label: string | null;
  status: "placed" | "preparing" | "delivered" | "cancelled";
  payment_status: "unpaid" | "paid";
  payment_method: string;
  total: string;
  note: string;
  allergy: string;
  via: string;
  created_at: string;
  paid_at: string | null;
  lines: MtoOrderLine[];
}

export interface MtoTable {
  id: string;
  label: string;
  zone: string;
  status: string;
}

export interface MtoMiraEvent {
  type: string;
  [key: string]: unknown;
}

export interface MtoMiraTurn {
  reply: string;
  events: MtoMiraEvent[];
  tool_calls: { name: string; arguments: Record<string, unknown>; source: string }[];
  cart: MtoCart;
}

export interface MtoSummary {
  date: string;
  orders: number;
  cancelled: number;
  sales: string;
  paid: string;
  unpaid: string;
  by_method: Record<string, string>;
  top_items: { name: string; quantity: number; amount: string }[];
}

export interface MtoSettings {
  promptpay_name: string;
  promptpay_qr: string;
}

/** The customer's local offset for "today" (Thailand +420). */
export const tzOffset = () => -new Date().getTimezoneOffset();

const base = "/v1/cafe/mto";
const table = (id: string) => `${base}/tables/${encodeURIComponent(id)}`;

export const mtoApi = {
  menu: (all = false, signal?: AbortSignal) => api<MtoMenu>(`${base}/menu`, { query: { all: all ? "true" : undefined }, signal }),
  tables: (signal?: AbortSignal) => api<{ items: MtoTable[] }>(`${base}/tables`, { signal }),
  cart: (seatId: string, signal?: AbortSignal) => api<MtoCart>(`${table(seatId)}/cart`, { signal }),
  addLine: (seatId: string, body: { item_id: string; option_ids: string[]; quantity: number; note?: string }) =>
    api<MtoCart>(`${table(seatId)}/cart/lines`, { method: "POST", body }),
  updateLine: (seatId: string, lineId: string, body: { quantity?: number; option_ids?: string[]; note?: string }) =>
    api<MtoCart>(`${table(seatId)}/cart/lines/${encodeURIComponent(lineId)}`, { method: "PATCH", body }),
  removeLine: (seatId: string, lineId: string) => api<MtoCart>(`${table(seatId)}/cart/lines/${encodeURIComponent(lineId)}`, { method: "DELETE" }),
  clear: (seatId: string) => api<MtoCart>(`${table(seatId)}/cart`, { method: "DELETE" }),
  setAllergy: (seatId: string, allergy: string) => api<MtoCart>(`${table(seatId)}/cart/allergy`, { method: "PUT", body: { allergy } }),
  submit: (seatId: string, confirmToken: string, idempotencyKey: string) =>
    api<MtoOrder>(`${table(seatId)}/cart/submit`, { method: "POST", body: { confirm_token: confirmToken }, headers: { "Idempotency-Key": idempotencyKey } }),
  mira: (seatId: string, text: string, language: "th" | "en", signal?: AbortSignal) =>
    api<MtoMiraTurn>(`${table(seatId)}/assistant`, { method: "POST", body: { text, language }, signal }),
  orders: (status: "open" | "today" | "all", signal?: AbortSignal) =>
    api<{ items: MtoOrder[] }>(`${base}/orders`, { query: { status, tz_offset_minutes: tzOffset() }, signal }),
  setStatus: (orderId: string, status: "preparing" | "delivered" | "cancelled") =>
    api<MtoOrder>(`${base}/orders/${encodeURIComponent(orderId)}/status`, { method: "POST", body: { status } }),
  markPaid: (orderId: string, method: "cash" | "promptpay") =>
    api<MtoOrder>(`${base}/orders/${encodeURIComponent(orderId)}/paid`, { method: "POST", body: { method } }),
  summary: (date?: string, signal?: AbortSignal) =>
    api<MtoSummary>(`${base}/summary`, { query: { date, tz_offset_minutes: tzOffset() }, signal }),
  setItemAvailable: (itemId: string, available: boolean) =>
    api<MtoItem>(`${base}/items/${encodeURIComponent(itemId)}`, { method: "PATCH", body: { available } }),
  setOptionAvailable: (optionId: string, available: boolean) =>
    api<MtoOption>(`${base}/options/${encodeURIComponent(optionId)}`, { method: "PATCH", body: { available } }),
  settings: (signal?: AbortSignal) => api<MtoSettings>(`${base}/settings`, { signal }),
  saveSettings: (body: MtoSettings) => api<MtoSettings>(`${base}/settings`, { method: "PUT", body }),
};

/** Options worth showing: defaults such as "ธรรมดา" / "ทานที่ร้าน" are left out unless asked for. */
export function shownOptions(options: MtoLineOption[], includeDefaults = false): MtoLineOption[] {
  return includeDefaults ? options : options.filter((o) => !o.default);
}

export function isTakeaway(options: MtoLineOption[]): boolean {
  return options.some((o) => o.name === "กลับบ้าน" || /take ?away/i.test(o.name));
}

/** A picture for a dish until shops can upload photos: rice, noodles/soup, or drink. */
export function dishEmoji(name: string, category = ""): string {
  const s = `${name} ${category}`;
  if (/เครื่องดื่ม|drink|น้ำ|ชา|กาแฟ|โค้ก|coke|cola/i.test(s)) return "🥤";
  if (/ต้ม|แกง|soup/i.test(s)) return "🍲";
  if (/ราดหน้า|ซีอิ๊ว|สุกี้|ก๋วยเตี๋ยว|บะหมี่|noodle/i.test(s)) return "🍜";
  if (/ไข่เจียว|omelet/i.test(s)) return "🍳";
  return "🍛";
}

/** Required groups the customer has not picked yet (a default counts as picked). */
export function missingGroups(groups: MtoGroup[], chosen: Set<string>): MtoGroup[] {
  return groups.filter(
    (g) => g.required && !g.options.some((o) => chosen.has(o.id)) && !g.options.some((o) => o.is_default && o.available),
  );
}
