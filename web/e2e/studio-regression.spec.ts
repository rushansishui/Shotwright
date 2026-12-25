import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("shotwright.ui-lang", "zh"));
});

test("恢复商品母版后保留批次，查询失败后可重试并下载", async ({ page }) => {
  const master = { id: "master", title: "测试母版", language: "zh-CN", product_ad: { sources: { one: {} } } };
  const job = { id: "render-master", state: "done", result: { render_id: "preview" } };
  const variants = Array.from({ length: 8 }, (_, i) => ({ id: "v" + i, title: "变体" + i }));
  const jobs = variants.map(v => ({ id: v.id, project_id: v.id, state: "running", progress: 0 }));
  const pack = { batch_id: "batch-123", master_revision: 1, variants, jobs, render_errors: {} };
  await page.route("**/studio/product-packages", route => route.fulfill({ json: { items: [master] } }));
  await page.route("**/studio/product-packages/master", route =>
    route.fulfill({ json: { project: master, job, pack } }));
  await page.route("**/renders/render-master", route => route.fulfill({ json: job }));
  let failed = false;
  await page.route("**/api/v2/renders/v*", async route => {
    const id = route.request().url().split("/").pop();
    if (!failed && id === "v0") {
      failed = true;
      return route.fulfill({ status: 503, json: { detail: "测试中断" } });
    }
    return route.fulfill({ json: { id, project_id: id, state: "done", progress: 1, result: { render_id: id } } });
  });
  await page.goto("/#/studio");
  await page.getByRole("button", { name: "继续", exact: true }).click();
  await expect(page.getByText(/批次进度更新已暂停/)).toBeVisible();
  await expect(page.getByText(/batch-123/)).toBeVisible();
  await page.getByRole("button", { name: "重新查询" }).click();
  await expect(page.locator(".studio-variant")).toHaveCount(8);
  await expect(page.getByRole("button", { name: /下载整套广告包/ })).toBeVisible();
  await expect(page.getByText(/批次进度更新已暂停/)).toBeHidden();
});

test("素材识别期间锁定编辑，完成后保留备注并恢复操作", async ({ page }) => {
  let finish!: () => void;
  const pending = new Promise<void>(resolve => { finish = resolve; });
  await page.route("**/materials/analyze", async route => {
    await pending;
    await route.fulfill({ json: { items: [{ ok: true, summary: "蓝色商品" }] } });
  });
  await page.goto("/#/");
  const form = page.locator(".materials");
  await form.locator('input[type="file"]').setInputFiles({
    name: "blue.svg", mimeType: "image/svg+xml", buffer: Buffer.from('<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1" fill="blue"/></svg>'),
  });
  const note = form.locator("input.input");
  await note.fill("正面");
  await form.getByRole("button", { name: /识别素材内容/ }).click();
  try {
    await expect(note).toBeDisabled();
    await expect(form.locator(".materials-drop")).toBeDisabled();
    await expect(form.locator("button.danger")).toBeDisabled();
  } finally {
    finish();
  }
  await expect(form.locator("textarea")).toHaveValue("蓝色商品");
  await expect(note).toBeEnabled();
  await expect(note).toHaveValue("正面");
});
