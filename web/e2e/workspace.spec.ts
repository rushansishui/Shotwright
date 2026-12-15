import { test, expect } from "@playwright/test";

test("SQLite 工作区可查看渲染历史、搜索素材和核对费用", async ({ page }) => {
  test.skip(process.env.SHOTWRIGHT_DATABASE_MODE !== "on", "requires SQLite mode");
  await page.goto("/#/workspace");
  const main = page.locator(".workspace");
  await expect(main.locator("h2").first()).toBeVisible();
  await main.getByRole("button", { name: /素材中心|Assets/ }).click();
  await expect(main.getByRole("searchbox")).toBeVisible();
  await main.getByRole("searchbox").fill("no-such-file-451236");
  await expect(main.getByText(/暂无记录|No records yet/)).toBeVisible();
  await main.getByRole("button", { name: /费用分析|Costs/ }).click();
  await expect(main.locator("h2").first()).toHaveText(/净费用|Net cost/);
  await expect(main.getByRole("alert")).toHaveCount(0);
});

test("任务中心筛选、成片链接和付费重试保护", async ({page})=>{
  const base={project_id:"a",title:"Forest",created:1700000000,progress:1};
  await page.route("**/api/v2/workspace/jobs",route=>route.fulfill({json:{
    items:[{...base,id:"ok",state:"done",finished:1700000065,render_id:"film",duration:23},
           {...base,id:"bad",title:"River",state:"failed",allow_paid:1,error:"sample failure"}],
    pending:[],generation:[{...base,id:"gen",provider:"demo",kind:"image_gen",shot_id:"shot1",state:"completed"}]
  }}));
  await page.goto("/#/workspace");
  const panel=page.locator(".task-panel");
  await expect(panel.getByText(/00:01:05/)).toBeVisible();
  await expect(panel.locator("a[download]")).toHaveAttribute("href","/api/v2/projects/a/renders/film/video.mp4");
  await panel.getByRole("button",{name:/预览|Preview/}).click();
  await expect(panel.locator("video")).toHaveAttribute("src","/api/v2/projects/a/renders/film/video.mp4");
  await panel.locator("button[data-state=failed]").click();
  await expect(panel.getByText("Forest")).toHaveCount(0);
  await expect(panel.getByText("sample failure")).toBeVisible();
  await expect(panel.getByRole("button",{name:/重试|Retry/})).toHaveCount(0);
  await panel.getByRole("searchbox").fill("no-match");
  await expect(panel.locator(".ws-item")).toHaveCount(0);
  await panel.getByRole("button",{name:/AI 生成|AI generation/}).click();
  await expect(panel.getByText(/AI 图片|AI image/)).toBeVisible();
});
