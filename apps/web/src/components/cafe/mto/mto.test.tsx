// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "@/i18n/I18nProvider";
import { dishEmoji, missingGroups, shownOptions, type MtoCart, type MtoGroup, type MtoItem, type MtoMenu, type MtoOrder } from "@/lib/mto";
import { listenWhileHeld } from "@/lib/voice";
import { MtoCartPanel } from "./MtoCart";
import { KitchenTicket } from "./MtoKitchen";
import { MtoOptionSheet } from "./MtoOptionSheet";
import { MtoOrderScreen, pendingQuestion } from "./MtoOrderScreen";

vi.mock("next/navigation", () => ({ usePathname: () => "/cafe/mto/order", useRouter: () => ({ push: vi.fn() }) }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const wrap = (ui: React.ReactNode) => render(<I18nProvider>{ui}</I18nProvider>);

const opt = (group: string, name: string, price = "0.00", isDefault = false) => ({ group, name, price, option_id: `o-${name}`, default: isDefault });
const cart = (over: Partial<MtoCart> = {}): MtoCart => ({
  seat_id: "t1",
  seat_label: "T1",
  version: 3,
  allergy: "",
  pending: null,
  problems: [],
  confirm_token: "tok-3",
  total: "125.00",
  lines: [
    {
      id: "l1",
      item_id: "kaprao",
      name: "ผัดกะเพรา",
      quantity: 1,
      note: "ถั่วฝักยาว",
      option_ids: [],
      options: [opt("เนื้อสัตว์", "หมูสับ"), opt("ไข่", "ไข่ดาว", "10.00"), opt("ขนาด", "ธรรมดา", "0.00", true), opt("ความเผ็ด", "เผ็ดน้อย"), opt("ไม่ใส่", "ไม่ใส่ถั่ว")],
      unit_price: "60.00",
      line_total: "60.00",
      error: null,
    },
    {
      id: "l2",
      item_id: "friedrice",
      name: "ข้าวผัด",
      quantity: 1,
      note: "",
      option_ids: [],
      options: [opt("เนื้อสัตว์", "กุ้ง", "15.00"), opt("ขนาด", "ธรรมดา", "0.00", true), opt("ทานที่ร้าน/กลับบ้าน", "กลับบ้าน")],
      unit_price: "65.00",
      line_total: "65.00",
      error: null,
    },
  ],
  ...over,
});
const handlers = () => ({ onQuantity: vi.fn(), onRemove: vi.fn(), onAllergy: vi.fn(), onClear: vi.fn(), onConfirm: vi.fn() });

describe("cart", () => {
  it("shows every dish with its chosen options, note, server prices and the total", () => {
    wrap(<MtoCartPanel cart={cart()} {...handlers()} />);
    expect(screen.getByText("ผัดกะเพรา")).toBeTruthy();
    expect(screen.getByText("หมูสับ · ไข่ดาว · เผ็ดน้อย · ไม่ใส่ถั่ว")).toBeTruthy(); // the default size is not repeated
    expect(screen.getByText("หมายเหตุ: ถั่วฝักยาว")).toBeTruthy();
    expect(screen.getByText("กลับบ้าน")).toBeTruthy();
    expect(screen.getByTestId("mto-total").textContent).toBe("125 บาท");
  });

  it("changes quantity and removes lines through the handlers", () => {
    const h = handlers();
    wrap(<MtoCartPanel cart={cart()} {...h} />);
    fireEvent.click(screen.getByRole("button", { name: "เพิ่ม ผัดกะเพรา อีก 1" }));
    expect(h.onQuantity).toHaveBeenCalledWith("l1", 2);
    fireEvent.click(screen.getAllByRole("button", { name: "ลบ" })[1]);
    expect(h.onRemove).toHaveBeenCalledWith("l2");
  });

  it("saves an allergy and shows it as a red bar with words", () => {
    const h = handlers();
    const { rerender } = wrap(<MtoCartPanel cart={cart()} {...h} />);
    fireEvent.change(screen.getByLabelText("แพ้อาหาร (ถ้ามี)"), { target: { value: "แพ้กุ้ง" } });
    fireEvent.click(screen.getByRole("button", { name: "บันทึก" }));
    expect(h.onAllergy).toHaveBeenCalledWith("แพ้กุ้ง");
    rerender(
      <I18nProvider>
        <MtoCartPanel cart={cart({ allergy: "แพ้กุ้ง" })} {...h} />
      </I18nProvider>,
    );
    expect(screen.getByText("แพ้อาหาร: แพ้กุ้ง")).toBeTruthy();
  });
});

describe("confirm button", () => {
  it("is large, shows the total, and confirms only when the server gave a token", () => {
    const h = handlers();
    wrap(<MtoCartPanel cart={cart()} {...h} />);
    const button = screen.getByRole("button", { name: "ยืนยันสั่งอาหาร · 125 บาท" });
    expect(button.className).toContain("min-h-16");
    fireEvent.click(button);
    expect(h.onConfirm).toHaveBeenCalledTimes(1);
  });

  it("is disabled for an empty cart, a sold-out line (no token) and while sending", () => {
    const h = handlers();
    const { rerender } = wrap(<MtoCartPanel cart={cart({ lines: [], total: "0.00", confirm_token: null })} {...h} />);
    const btn = () => screen.getByRole("button", { name: /ยืนยันสั่งอาหาร|กำลังส่ง/ }) as HTMLButtonElement;
    expect(btn().disabled).toBe(true);
    const sold = cart({ confirm_token: null });
    sold.lines[0] = { ...sold.lines[0], error: "ITEM_UNAVAILABLE", line_total: null, unit_price: null };
    rerender(
      <I18nProvider>
        <MtoCartPanel cart={sold} {...h} />
      </I18nProvider>,
    );
    expect(btn().disabled).toBe(true);
    expect(screen.getByText("สั่งไม่ได้แล้ว (หมด) กรุณาลบออก")).toBeTruthy();
    rerender(
      <I18nProvider>
        <MtoCartPanel cart={cart()} busy {...h} />
      </I18nProvider>,
    );
    expect(btn().disabled).toBe(true);
    fireEvent.click(btn());
    expect(h.onConfirm).not.toHaveBeenCalled();
  });
});

const groups: MtoGroup[] = [
  {
    id: "g-meat", name: "เนื้อสัตว์", multi: false, required: true, sort: 0,
    options: [
      { id: "pork", group_id: "g-meat", name: "หมูสับ", aliases: [], alias_notes: {}, price_delta: "0.00", is_default: false, available: true, sort: 0 },
      { id: "shrimp", group_id: "g-meat", name: "กุ้ง", aliases: [], alias_notes: {}, price_delta: "15.00", is_default: false, available: false, sort: 1 },
    ],
  },
  {
    id: "g-egg", name: "ไข่", multi: false, required: false, sort: 1,
    options: [{ id: "fried", group_id: "g-egg", name: "ไข่ดาว", aliases: [], alias_notes: {}, price_delta: "10.00", is_default: false, available: true, sort: 0 }],
  },
  {
    id: "g-no", name: "ไม่ใส่", multi: true, required: false, sort: 2,
    options: [
      { id: "noveg", group_id: "g-no", name: "ไม่ใส่ผัก", aliases: [], alias_notes: {}, price_delta: "0.00", is_default: false, available: true, sort: 0 },
      { id: "nomsg", group_id: "g-no", name: "ไม่ใส่ผงชูรส", aliases: [], alias_notes: {}, price_delta: "0.00", is_default: false, available: true, sort: 1 },
    ],
  },
];
const kaprao: MtoItem = { id: "kaprao", category_id: "c1", name: "ผัดกะเพรา", description: "", aliases: ["กะเพรา"], price: "50.00", available: true, orderable: true, sort: 0, option_group_ids: ["g-meat", "g-egg", "g-no"] };

describe("tap ordering", () => {
  it("needs the required choice, previews the price, and sends the chosen option ids", () => {
    const onAdd = vi.fn();
    wrap(<MtoOptionSheet item={kaprao} groups={groups} onAdd={onAdd} onClose={vi.fn()} />);
    const add = () => screen.getByRole("button", { name: /เลือกเนื้อสัตว์ก่อน|ใส่ตะกร้า/ }) as HTMLButtonElement;
    expect(add().disabled).toBe(true);
    expect((screen.getByRole("radio", { name: /กุ้ง/ }) as HTMLButtonElement).disabled).toBe(true); // sold out
    fireEvent.click(screen.getByRole("radio", { name: /หมูสับ/ }));
    fireEvent.click(screen.getByRole("radio", { name: /ไข่ดาว/ }));
    fireEvent.click(screen.getByRole("checkbox", { name: "ไม่ใส่ผัก" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "ไม่ใส่ผงชูรส" }));
    fireEvent.click(screen.getByRole("button", { name: "เพิ่ม ผัดกะเพรา อีก 1" }));
    expect(add().textContent).toBe("ใส่ตะกร้า · 120 บาท");
    fireEvent.click(add());
    expect(onAdd).toHaveBeenCalledWith(["pork", "fried", "noveg", "nomsg"], 2, "");
  });

  it("knows which required groups are missing", () => {
    expect(missingGroups(groups, new Set()).map((g) => g.name)).toEqual(["เนื้อสัตว์"]);
    expect(missingGroups(groups, new Set(["pork"]))).toEqual([]);
    expect(shownOptions([opt("ขนาด", "ธรรมดา", "0.00", true), opt("ขนาด", "พิเศษ", "10.00")]).map((o) => o.name)).toEqual(["พิเศษ"]);
    expect(dishEmoji("ชาเย็น", "เครื่องดื่ม")).toBe("🥤");
  });
});

const order: MtoOrder = {
  id: "o1", number: 7, seat_label: "T1", status: "placed", payment_status: "unpaid", payment_method: "counter", total: "125.00", note: "",
  allergy: "แพ้กุ้ง", via: "table", created_at: new Date().toISOString(), paid_at: null,
  lines: cart().lines.map((l) => ({ item_id: l.item_id, name: l.name, unit_price: l.unit_price ?? "0", quantity: l.quantity, line_total: l.line_total ?? "0", options: l.options, note: l.note })),
};

describe("kitchen ticket", () => {
  it("shows the allergy as a red alert with text, every option, the note and take-away", () => {
    const onStatus = vi.fn();
    wrap(<KitchenTicket order={order} onStatus={onStatus} />);
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("แพ้อาหาร: แพ้กุ้ง");
    expect(alert.className).toContain("bg-bad");
    expect(screen.getByText("หมูสับ · ไข่ดาว · เผ็ดน้อย · ไม่ใส่ถั่ว")).toBeTruthy();
    expect(screen.getByText("หมายเหตุ: ถั่วฝักยาว")).toBeTruthy();
    expect(screen.getAllByText("กลับบ้าน").length).toBe(1);
    fireEvent.click(screen.getByRole("button", { name: "เริ่มทำ" }));
    expect(onStatus).toHaveBeenCalledWith("preparing");
  });
});

const menu: MtoMenu = { categories: [{ id: "c1", name: "อาหารจานเดียว", sort: 0, active: true }], items: [kaprao], groups };

describe("order screen", () => {
  it("submits with the cart's token and an Idempotency-Key, then shows the order number", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url.includes("/cart/submit")) return json(order, 201);
      if (url.includes("/cart")) return json(cart());
      if (url.includes("/menu")) return json(menu);
      if (url.includes("/settings")) return json({ promptpay_name: "", promptpay_qr: "" });
      return json({ error: { code: "NOT_FOUND", message: "no" } }, 404);
    }));
    wrap(<MtoOrderScreen seatId="t1" />);
    const confirm = await screen.findByRole("button", { name: "ยืนยันสั่งอาหาร · 125 บาท" });
    fireEvent.click(confirm);
    expect(await screen.findByText("สั่งแล้วค่ะ ออเดอร์ #7")).toBeTruthy();
    const submit = calls.find((c) => c.url.includes("/cart/submit"))!;
    expect(JSON.parse(String(submit.init?.body))).toEqual({ confirm_token: "tok-3" });
    expect((submit.init?.headers as Record<string, string>)["Idempotency-Key"]).toBeTruthy();
    expect(screen.getByText("แพ้อาหาร: แพ้กุ้ง")).toBeTruthy();
  });

  it("asks the customer to look again when the cart changed after it was shown", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.includes("/cart/submit")) return json({ error: { code: "CART_CHANGED", message: "changed" } }, 409);
      if (url.includes("/cart")) return json(cart());
      if (url.includes("/menu")) return json(menu);
      return json({ promptpay_name: "", promptpay_qr: "" });
    }));
    wrap(<MtoOrderScreen seatId="t1" />);
    fireEvent.click(await screen.findByRole("button", { name: "ยืนยันสั่งอาหาร · 125 บาท" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("กรุณาตรวจตะกร้าแล้วกดยืนยันอีกครั้ง"));
  });

  it("names what Mira is still asking about", () => {
    const waiting = cart({ pending: { queue: [{ item_id: "kaprao", quantity: 1, option_ids: [], note: "", group_id: "g-meat" }] } });
    expect(pendingQuestion(waiting, menu)).toBe("ผัดกะเพรา — เนื้อสัตว์");
  });
});

describe("hold to talk", () => {
  it("returns what was heard when the button is released, even before it turned final", async () => {
    class FakeRecognition {
      lang = "";
      continuous = false;
      interimResults = false;
      onresult: ((e: unknown) => void) | null = null;
      onerror: ((e: { error: string }) => void) | null = null;
      onend: (() => void) | null = null;
      start() {
        setTimeout(() => this.onresult?.({ resultIndex: 0, results: [{ isFinal: false, 0: { transcript: "กะเพราหมูสับ" } }] }), 0);
      }
      stop() {
        setTimeout(() => this.onend?.(), 0);
      }
      abort() {
        this.onerror?.({ error: "aborted" });
        setTimeout(() => this.onend?.(), 0);
      }
    }
    vi.stubGlobal("SpeechRecognition", FakeRecognition);
    const held = listenWhileHeld("th-TH");
    await new Promise((r) => setTimeout(r, 5));
    held.stop();
    await expect(held.result).resolves.toBe("กะเพราหมูสับ");
    const cancelled = listenWhileHeld("th-TH");
    cancelled.cancel();
    await expect(cancelled.result).rejects.toMatchObject({ code: "aborted" });
  });
});
