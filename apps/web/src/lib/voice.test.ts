import { describe, expect, it } from "vitest";
import { speechChunks } from "./voice";

describe("speechChunks", () => {
  it("keeps a short reply in one piece", () => {
    expect(speechChunks("รับทราบค่ะ")).toEqual(["รับทราบค่ะ"]);
  });

  it("starts with a short first piece and never loses or reorders words", () => {
    const text =
      "สวัสดีค่ะคุณเอ วันนี้มีงานกำลังทำอยู่ 3 งาน และรอคุณตัดสินใจ 1 งาน งบประมาณเดือนนี้ใช้ไปแล้ว 42 เปอร์เซ็นต์ " +
      "ทีมขายส่งใบเสนอราคาไปแล้ว 5 ใบ ใบแจ้งหนี้ที่เกินกำหนดมี 2 ใบ อยากให้มิราช่วยอะไรบอกได้เลยนะคะ";
    const chunks = speechChunks(text, 80, 260);
    expect(chunks.length).toBeGreaterThan(1);
    expect(chunks[0].length).toBeLessThanOrEqual(80);
    for (const c of chunks.slice(1)) expect(c.length).toBeLessThanOrEqual(260);
    expect(chunks.join(" ")).toBe(text.trim());
  });

  it("ends the first piece at the first sentence end", () => {
    const chunks = speechChunks("Hello Alex, welcome back. You have three jobs running and one waiting for you.", 80, 260);
    expect(chunks[0]).toBe("Hello Alex, welcome back.");
    expect(chunks[1]).toBe("You have three jobs running and one waiting for you.");
  });

  it("cuts a long run without spaces at the limit", () => {
    const run = "ก".repeat(200);
    const chunks = speechChunks(run, 80, 100);
    expect(chunks.map((c) => c.length)).toEqual([80, 100, 20]);
    expect(chunks.join("")).toBe(run);
  });

  it("returns nothing for empty text", () => {
    expect(speechChunks("   ")).toEqual([]);
  });
});
