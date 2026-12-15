import { expect, test } from "@playwright/test";

test("项目列表能加载第二页、搜索未加载的标题并重试", async ({ page }) => {
  const prefix = "分页" + Date.now();
  for (let i = 0; i < 21; i++) {
    const title = prefix + "-" + i;
    const response = await page.request.post("/api/v2/projects", {
      data: { mode: "split", title, script: title + "。这是本地分页测试。" },
    });
    expect(response.ok()).toBeTruthy();
  }
  await page.goto("/");
  const cards = page.locator(".project-card");
  await expect(cards).toHaveCount(20);
  const search = page.locator(".projects-search input");
  await search.fill(prefix + "-0");
  await expect(cards).toHaveCount(1);
  await expect(cards.first()).toContainText(prefix + "-0");
  await search.fill(prefix);
  await expect(cards).toHaveCount(20);
  await page.route("**/projects/page?**", (route) => route.abort(), { times: 1 });
  await page.locator(".projects-more").click();
  await page.locator('[role="alert"] .projects-more').click();
  await expect(cards).toHaveCount(21);
  await expect(cards.last()).toContainText(prefix + "-0");
});
