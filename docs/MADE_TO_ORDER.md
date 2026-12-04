# Made-to-order restaurant mode (ร้านอาหารตามสั่ง)

Customers at a table order Thai à-la-carte dishes by talking to Mira ("กะเพราหมูสับไข่ดาว เผ็ดน้อย ไม่ใส่ถั่วฝักยาว
แล้วก็ข้าวผัดกุ้งอีกจานกลับบ้าน") or by tapping a picture menu. Mira reads the whole order back with the server's prices,
the customer presses **Confirm**, and the order appears on the kitchen screen with every option, note and allergy.

## Turning it on

The mode is the `made_to_order` module of Smart Café. It is off by default and independent of the other café modules.

```
# apps/api/.env
CAFE_ENABLED=true
CAFE_MODULES=devices,sessions,launcher,assistant,assist,orders,made_to_order   # add made_to_order to your list

# apps/web/.env.local (shows the Café menu entry)
NEXT_PUBLIC_CAFE_ENABLED=true
```

Then migrate the database and, optionally, load the sample menu:

```
cd apps/api
uv run alembic upgrade head                           # migration 0015
uv run python -m app.cafe.mto_seed --org-slug <your-org-slug>
```

With the module off every `/v1/cafe/mto/*` route answers `404 FEATURE_DISABLED` and the web pages show "module not
enabled". Nothing else changes: the café's own food orders (`orders`) keep working without option groups.

## Screens

| Page | Who | What |
|---|---|---|
| `/cafe/mto/order` | Customer (a tablet at the table, signed in by staff) | Hold-to-talk button for Mira, a typed-order box, the picture menu (tap ordering works end to end without speaking), the cart always visible, an allergy field, and one large Confirm button. After ordering: the order number, total and the shop's PromptPay QR. Staff pick the table once; the tablet remembers it (`?table=<id>` also works). |
| `/cafe/mto/kitchen` | Kitchen | Open orders, oldest first, in large type. Options and notes are spelled out. An allergy is a red bar with the words "แพ้อาหาร: …". Buttons: รับแล้ว → กำลังทำ → เสร็จ. Refreshes every 4 s. |
| `/cafe/mto` | Counter staff | Today's orders with "รับเงินสด" / "ชำระแล้ว (พร้อมเพย์)" and the QR, today's sales summary, switches to take dishes and options off sale, and the PromptPay QR upload (owner/admin). |

## Adding dishes, options and spoken names

The sample menu (`apps/api/app/cafe/mto_seed.py`) is the quickest template: edit its lists and run it again (it only
adds what is missing, so prices the shop changed are kept). Through the API (owner/admin):

1. **Option group**: `POST /v1/cafe/mto/option-groups`
   ```json
   {"name": "เนื้อสัตว์", "multi": false, "required": true,
    "options": [{"name": "หมูสับ", "price_delta": "0"}, {"name": "หมูกรอบ", "price_delta": "10"},
                {"name": "ทะเล", "price_delta": "20", "aliases": ["ทะเลรวม", "ซีฟู้ด"]}]}
   ```
   - `multi`: false = one choice (meat, egg, size, spice, eat here/take away); true = any number ("ไม่ใส่": ผัก/ถั่ว/ผงชูรส).
   - `required`: the customer must choose. If an option has `is_default: true` (e.g. ขนาด ธรรมดา) it is used when
     nothing is said; with no default (meat) Mira asks.
   - Add options later with `POST /v1/cafe/mto/option-groups/{id}/options`.
2. **Dish**: `POST /v1/cafe/mto/items` with `category_id`, `name`, `price` (text, e.g. `"50"`), `aliases`, and
   `option_group_ids` in the order the kitchen should read them. Categories: `POST /v1/cafe/mto/categories`.
3. **Spoken names (aliases)**: dish `aliases` (`"กะเพรา"`, `"กระเพรา"` for ผัดกะเพรา) and option `aliases`
   (`"ไม่เอาผัก"` for ไม่ใส่ผัก). An option's `alias_notes` maps a phrase to the option **plus a kitchen note**:
   `{"ไข่ดาวไม่สุก": "ไข่ไม่สุก"}` on ไข่ดาว, `{"ไม่ใส่ถั่วฝักยาว": "ถั่วฝักยาว"}` on ไม่ใส่ถั่ว.
   Avoid short aliases that hide inside other words (e.g. "ใหญ่" would match "หอมใหญ่").
4. **Sold out**: staff switch a dish or a single option off on `/cafe/mto` (or `PATCH /v1/cafe/mto/items/{id}`
   / `PATCH /v1/cafe/mto/options/{id}` with `{"available": false}`). Staff may only change availability; names and
   prices need owner/admin.
5. **Tables**: `POST /v1/cafe/mto/tables` `{"label": "T7"}` (the seed adds T1–T6 and TA for take-away).

## How ordering works (and the rules Mira follows)

- **Prices only from the server.** A line costs the dish price plus each chosen option's `price_delta`, worked out
  by the server from the menu on every read and again when the order is placed. Mira's sentences are templates
  filled from those results; a model, when used, only chooses tools and names.
- **Never guess.** A required choice that was not said ("กะเพรา" alone, or "ผัดซีอิ๊วหมู" where "หมู" is not an
  option) or two answers for one choice ("หมูสับไก่") makes Mira ask, listing the choices with their extra price.
  The dish waits in the cart's queue until answered ("หมูสับค่ะ").
- **Read back before confirming.** After every change Mira reads the whole cart with the total and asks the customer
  to press Confirm.
- **Only the customer's tap places the order.** The server gives the cart a confirmation token tied to its version and
  total. `POST …/cart/submit` refuses a missing token (`CONFIRMATION_REQUIRED`) and a token for an older cart or price
  (`CART_CHANGED`). Mira has no submit tool; if a model asks for `submit_order` anyway it is refused and Mira tells the
  customer to press the button. Submit takes an `Idempotency-Key`, so a double tap orders once.
- **Allergies.** "แพ้กุ้ง", "แพ้อาหารทะเล" (or the allergy field) is stored on the order as said and shown to the
  kitchen and counter in a red bar with text. Mira says she will tell the staff and that she cannot confirm any dish is
  safe; she never says a dish is safe.
- **Sold out.** Mira says so and offers available dishes from the same category (those with the same options first),
  or other choices for a sold-out option.
- **Payment.** No payment provider is connected (as in the Smart Café PRD). The customer pays cash or scans the shop's
  own fixed PromptPay QR; staff check the money themselves and press "รับเงินสด" or "ชำระแล้ว (พร้อมเพย์)".
- **PDPA.** Nothing about the customer is collected: an order holds the table, dishes, options, notes and the allergy
  text the customer chose to give. No name or phone number.
- **Tenants.** Every row carries `organization_id`; every query filters on it (tested).

## API summary

All under `/v1/cafe/mto`, signed-in staff unless noted (admin = owner/admin).

| Method | Path | |
|---|---|---|
| GET | `/menu?all=` | categories, dishes (`orderable`, `option_group_ids`), option groups |
| POST | `/categories`, `/items`, `/option-groups`, `/option-groups/{id}/options` | admin |
| PATCH | `/items/{id}`, `/options/{id}`, `/option-groups/{id}` | staff: `available` only; admin: everything |
| GET/POST | `/tables` | list / create (admin) |
| GET | `/tables/{id}/cart` | the cart, priced, with `confirm_token` when it can be ordered |
| POST/PATCH/DELETE | `/tables/{id}/cart/lines[/{line}]` | add / change / remove a line |
| PUT | `/tables/{id}/cart/allergy` | `{"allergy": "แพ้กุ้ง"}` |
| DELETE | `/tables/{id}/cart` | empty the cart |
| POST | `/tables/{id}/cart/submit` | `{"confirm_token"}` + `Idempotency-Key` |
| POST | `/tables/{id}/assistant` | Mira: `{"text", "language", "use_ai"}` → reply, events, tool calls, cart |
| GET | `/orders?status=open\|today\|all` | kitchen (open, oldest first) / counter |
| POST | `/orders/{id}/status`, `/orders/{id}/paid` | `preparing`/`delivered`/`cancelled`; `{"method": "cash"\|"promptpay"}` |
| GET | `/summary?date=` | one local day's sales (default today, `tz_offset_minutes=420`) |
| GET/PUT | `/settings` | PromptPay name and QR picture (PUT: admin) |

Mira's tools (`app/cafe/mto_assistant.py`): `search_menu`, `add_to_cart`, `update_cart`, `remove_from_cart`,
`read_cart`, `set_allergy`. Rules handle Thai without any AI cost; `use_ai: true` with an OpenAI key lets the model pick
the same tools and falls back to the rules when the model is unavailable.

## Tests

- `apps/api/tests/test_cafe_mto.py`: option pricing, required/one-choice rules, sold-out dish and option, submit
  refused without or with a stale token, kitchen sees options/note/allergy, status and payment, daily summary, flag
  off, staff vs admin, tenant isolation, PromptPay settings, seed is repeatable.
- `apps/api/tests/test_cafe_mto_mira.py` + `tests/fixtures/mto_utterances_th.json`: 28 spoken Thai sentences with the
  expected cart, question, allergy or reply; the acceptance sentence end to end to the kitchen; a model that calls
  `submit_order` is refused; model tool calls priced by the server; model offline falls back to rules.
- `apps/web/src/components/cafe/mto/mto.test.tsx`: cart, Confirm button (enabled only with a token, sends the token
  and an Idempotency-Key, handles `CART_CHANGED`), tap-ordering sheet, kitchen ticket, hold-to-talk helper.

## Known limitations

- **No dish photos yet**: the picture menu shows an icon per kind of dish (rice, noodles, soup, drink). An image
  field and upload are a follow-up.
- **The table tablet is a staff sign-in.** There is no separate customer identity; anyone at the tablet acts with
  that staff account's café permissions (the screen only offers ordering). Use a member-role account for tablets.
- **The confirmation token proves the screen showed that cart, not that a human pressed the button.** A client with
  the staff session could call submit itself; the protection is against Mira or a model ordering, and against
  ordering something the customer did not see.
- **Shared menu with the café's own food orders.** Made-to-order dishes live in the same menu tables as the `orders`
  module, so a shop may have both a fixed "ข้าวกะเพราหมูสับไข่ดาว" and a made-to-order "ผัดกะเพรา". Where several
  dishes match the same words, Mira picks the one whose options explain the words that follow (so "กะเพราหมูสับไข่ดาว
  เผ็ดน้อย" is ผัดกะเพรา with หมูสับ, ไข่ดาว, เผ็ดน้อย), and the dish's own name wins a tie. Option words a dish does not
  offer ("ข้าวผัดหมูกลับบ้าน" when ข้าวผัดหมู has no take-away choice) are read back as "not available for this dish",
  never dropped silently. The kitchen screen also lists open orders from the `orders` module (one kitchen).
- **Thai rules cover common phrasing**, not everything: free-form changes ("เปลี่ยน…เป็น…") apply to the last line
  of that dish; unknown words after "ไม่ใส่/ไม่เอา" become a kitchen note; a word that is not a dish or option is never
  guessed (Mira asks). English works for replies and for English aliases, not as a full parser.
- **Speech recognition** is the browser's (Web Speech API; Chrome/Edge send audio to their vendor). In a noisy shop or
  without a microphone, tap or type. The microphone itself was not exercised in automated tests (mocked).
- **One cart per table**: two tablets at one table share it (it refreshes every 15 s).
- **No receipts, refunds or tax invoices**; payment is recorded only as staff confirm it.
