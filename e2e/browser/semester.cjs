// Run once against a reset kind stand. All merchant actions use the rendered UI.
const assert = require("node:assert/strict");
const { execFile } = require("node:child_process");
const { createHash } = require("node:crypto");
const fs = require("node:fs/promises");
const path = require("node:path");
const { parseArgs, promisify } = require("node:util");
const { chromium } = require("playwright");

const { values } = parseArgs({ options: {
  url: { type: "string", default: "http://127.0.0.1:3100" },
  output: { type: "string" },
  screenshot: { type: "string" },
  headed: { type: "boolean", default: false },
} });
const fixtures = path.resolve(__dirname, "../../dataplane/testdata/wasm");
const waitBinding = path.resolve(__dirname, "../../deploy/kind/wait_binding.py");
const execFileAsync = promisify(execFile);
const customer = "c-loyal";
const tea = { shop: "merchant-a", name: "Чайная лавка", product: "Чай сенча", id: "tea-sencha", subtotal: 45000 };
const coffee = { shop: "merchant-b", name: "Кофейня на углу", product: "Кофе Эфиопия", id: "coffee-ethiopia", subtotal: 89000 };
const rubles = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB", minimumFractionDigits: 0 });
const normalize = (text) => text.replace(/\s+/gu, " ").trim();

async function cart(context, item) {
  const page = await context.newPage();
  await page.goto(values.url);
  await page.getByRole("link", { name: `Открыть магазин «${item.name}»` }).click();
  await page.getByRole("button", { name: `В корзину: ${item.product}` }).click();
  await page.getByLabel("Демо-покупатель").selectOption(customer);
  return page;
}

async function checkout(page, item, outcome, percent) {
  await page.bringToFront();
  const [response] = await Promise.all([
    page.waitForResponse((response) =>
      response.request().method() === "POST"
      && new URL(response.url()).pathname === `/shop/api/shops/${item.shop}/checkout`),
    page.getByRole("button", { name: /^(Рассчитать итог|Пересчитать)$/ }).click(),
  ]);
  assert.equal(response.status(), 200);
  assert.equal(response.fromServiceWorker(), false);
  const requestId = await response.headerValue("x-request-id");
  assert.match(requestId ?? "", /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i);
  const result = await response.json();
  const fallback = outcome !== "ok";
  const total = item.subtotal - item.subtotal * percent / 100;
  assert.equal(result.shop_id, item.shop);
  assert.equal(result.customer_id, customer);
  assert.deepEqual(result.lines.map((line) => [line.product_id, line.quantity]), [[item.id, 1]]);
  assert.deepEqual([result.subtotal, result.total, result.discount.percent, result.discount.outcome, result.discount.fallback],
    [item.subtotal, total, percent, outcome, fallback]);

  const status = page.getByRole("status").filter({ has: page.getByText("Итого", { exact: true }) });
  const amount = status.getByText("Итого", { exact: true }).locator("..").locator("dd");
  await status.getByText(outcome, { exact: true }).waitFor();
  await status.getByText(`fallback=${fallback}`, { exact: true }).waitFor();
  assert.equal(normalize(await amount.innerText()), normalize(rubles.format(total / 100)));
  if (outcome === "handler_error" && values.screenshot) {
    await fs.mkdir(path.dirname(values.screenshot), { recursive: true });
    await status.screenshot({ path: values.screenshot });
  }
  return { shop: item.shop, customer, product: item.id, quantity: 1, total_kopecks: result.total,
    percent: result.discount.percent, outcome: result.discount.outcome, fallback: result.discount.fallback,
    request_id: requestId, visible: normalize(await status.innerText()) };
}

async function moduleFile(name) {
  const file = path.join(fixtures, name);
  const hash = createHash("sha256").update(await fs.readFile(file)).digest("hex");
  return { file, hash: `sha256:${hash}`, short: hash.slice(0, 12) };
}

function versionRow(page, version) {
  return page.getByRole("row").filter({ has: page.getByTitle(version.hash, { exact: true }) });
}

async function upload(page, version) {
  await page.bringToFront();
  await page.getByRole("button", { name: "Загрузить модуль" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Файл модуля").setInputFiles(version.file);
  await dialog.getByRole("button", { name: "Загрузить и проверить" }).click();
  const row = versionRow(page, version);
  await row.getByRole("cell", { name: "Проверка пройдена", exact: true }).waitFor();
  await row.getByRole("cell", { name: "Не активна", exact: true }).waitFor();
  return { file: path.basename(version.file), hash: version.hash, visible: normalize(await row.innerText()) };
}

async function activate(page, version) {
  await page.bringToFront();
  const row = versionRow(page, version);
  await row.getByRole("button", { name: `Активировать ${version.short}` }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Активировать", exact: true }).click();
  await row.getByRole("cell", { name: "Активна", exact: true }).waitFor();
  const binding = page.getByText(`Активная версия: ${version.short}`, { exact: true });
  await binding.waitFor();
  await page.getByText("Активная версия сохранена", { exact: true }).waitFor();
  // The dialog confirms the control-plane write. Observe snapshot delivery
  // without invoking the hook, so the next storefront click is the first checkout.
  const start = performance.now();
  const python = process.platform === "win32" ? "python" : "python3";
  const { stdout } = await execFileAsync(python, ["-B", waitBinding, version.hash], { timeout: 60000 });
  const { snapshot_version, pods } = JSON.parse(stdout);
  assert.ok(Number.isInteger(snapshot_version) && snapshot_version > 0);
  assert.ok(Array.isArray(pods) && pods.length > 0 && pods.every((name) => typeof name === "string"));
  return { hash: version.hash, snapshot_version, pods, propagation_wait_ms: Math.round(performance.now() - start),
    visible: normalize(await binding.innerText()) };
}

async function run() {
  const [v1, v2] = await Promise.all([moduleFile("discount.wasm"), moduleFile("discount-v2.wasm")]);
  const browser = await chromium.launch({ headless: !values.headed });
  try {
    const context = await browser.newContext({ locale: "ru-RU", serviceWorkers: "block" });
    context.setDefaultTimeout(45000);
    const evidence = { started_at: new Date().toISOString(), browser: `Chromium ${browser.version()}`, steps: [] };
    const start = performance.now();
    async function record(step, action) {
      console.error(step);
      const observed = await action();
      evidence.steps.push({ step, elapsed_ms: Math.round(performance.now() - start), ...observed });
    }

    const shop = await cart(context, tea);
    await record("baseline", () => checkout(shop, tea, "no_handler", 0));
    const control = await cart(context, coffee);
    await record("control_before", () => checkout(control, coffee, "ok", 25));
    await shop.bringToFront();
    const [consolePage] = await Promise.all([
      shop.waitForEvent("popup"),
      shop.getByRole("button", { name: "Мои скрипты" }).click(),
    ]);
    await consolePage.getByRole("link", { name: "Открыть checkout.discount" }).click();
    await consolePage.getByText("Активной версии нет", { exact: true }).waitFor();
    await consolePage.getByText("Версий пока нет.", { exact: false }).waitFor();
    await record("validate_v1", () => upload(consolePage, v1));
    await record("activate_v1", () => activate(consolePage, v1));
    await record("discount_v1", () => checkout(shop, tea, "ok", 10));
    await record("validate_v2", () => upload(consolePage, v2));
    await record("activate_v2", () => activate(consolePage, v2));
    await record("guest_error_v2", () => checkout(shop, tea, "handler_error", 0));
    await record("control_during_error", () => checkout(control, coffee, "ok", 25));
    await record("reactivate_v1", () => activate(consolePage, v1));
    await record("rollback_v1", () => checkout(shop, tea, "ok", 10));
    await record("control_after", () => checkout(control, coffee, "ok", 25));
    evidence.duration_ms = Math.round(performance.now() - start);
    assert.ok(evidence.duration_ms < 300000, "Браузерный сценарий превысил пять минут");
    const json = JSON.stringify(evidence, null, 2) + "\n";
    if (values.output) {
      await fs.mkdir(path.dirname(values.output), { recursive: true });
      await fs.writeFile(values.output, json);
    } else {
      process.stdout.write(json);
    }
  } finally {
    await browser.close();
  }
}

run().catch((error) => {
  console.error(error.message.replace(/([#?&]token=)[^\s&"']+/gi, "$1[redacted]"));
  process.exitCode = 1;
});
