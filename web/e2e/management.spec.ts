import { test, expect } from "@playwright/test";

test("项目管理支持搜索、收藏和回收站恢复", async ({ page, request }) => {
  test.skip(process.env.SHOTWRIGHT_DATABASE_MODE !== "on");
  const script = "松鼠森林" + Date.now();
  const response = await request.post("/api/v2/projects", { data: {mode:"split",script,voice:{provider:"silent"}} });
  expect(response.ok()).toBeTruthy();
  const {id} = await response.json();
  await page.goto("/#/workspace");
  await page.locator(".workspace").getByRole("button",{name:/项目管理|^Projects$/}).click();
  const main = page.locator(".pm");
  await main.getByRole("searchbox").fill(script);
  const item = main.locator("article").filter({has:page.locator('a[href="#/p/'+id+'"]')});
  await item.getByText(/☆/).click();
  await expect(item.getByText(/★/)).toBeVisible();
  await main.getByRole("button",{name:/^(收藏|Favorites)$/}).click();
  page.once("dialog", d=>d.accept());
  await item.getByText(/移入回收站|Move to trash/).click();
  await expect(item).toHaveCount(0);
  await main.getByRole("button",{name:/^(回收站|Trash)$/}).click();
  await main.locator(".ws-row").filter({hasText:id}).getByText(/^(恢复|Restore)$/).click();
  await expect(main.getByText(id,{exact:false})).toHaveCount(0);
  await main.getByRole("button",{name:/^(收藏|Favorites)$/}).click();
  await expect(item).toBeVisible();
});

test("维护工具支持窄屏检查数据库与保存备份计划",async({page})=>{
  test.skip(process.env.SHOTWRIGHT_DATABASE_MODE!=="on");
  await page.setViewportSize({width:390,height:844});
  await page.goto("/#/workspace");
  const main=page.locator(".workspace");
  await main.getByRole("button",{name:/项目管理|^Projects$/}).click();
  await main.getByRole("button",{name:/备份恢复|^Backups$/}).click();
  const tools=main.locator(".pm-tools");
  await tools.getByRole("button",{name:/健康检查|Check health/}).click();
  await expect(tools.getByRole("status")).toContainText(/检查通过|checks passed/);
  await tools.getByRole("checkbox").uncheck();
  await tools.getByRole("spinbutton").first().fill("12");
  await tools.getByRole("button",{name:/保存计划|Save schedule/}).click();
  await expect(tools.getByText(/备份计划已保存|Schedule saved/)).toBeVisible();
  await expect(tools.getByRole("spinbutton").first()).toHaveValue("12");
  expect(await tools.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1);
});

test("打开项目后进入最近列表，备份可在独立目录恢复",async({page,request})=>{
  test.skip(process.env.SHOTWRIGHT_DATABASE_MODE!=="on");
  const created=await request.post("/api/v2/projects",{data:{mode:"split",script:"时间记录"+Date.now(),voice:{provider:"silent"}}});
  const {id}=await created.json();
  const tracked=page.waitForResponse(r=>r.url().endsWith("/workspace/projects/"+id+"/opened"));
  await page.goto("/#/p/"+id);
  expect((await tracked).ok()).toBeTruthy();
  await page.goto("/#/workspace");
  const main=page.locator(".workspace");
  await main.getByRole("button",{name:/项目管理|^Projects$/}).click();
  await main.getByRole("button",{name:/最近打开|Recent/}).click();
  await expect(main.locator('h2 a[href="#/p/'+id+'"]')).toBeVisible();
  await main.getByRole("button",{name:/备份恢复|Backups/}).click();
  await main.getByRole("button",{name:/创建完整备份|Create backup/}).click();
  await expect(main.getByText(/完整备份已创建|Backup created/)).toBeVisible({timeout:60000});
  page.once("dialog", d=>d.accept());
  await main.getByRole("button",{name:/异地恢复|Restore migrated copy/}).first().click();
  await expect(main.getByText(/restored-/)).toBeVisible({timeout:60000});
});

test("系统管理展示概览与诊断", async ({page})=>{
  test.skip(process.env.SHOTWRIGHT_DATABASE_MODE!=="on");
  await page.goto("/#/workspace");
  const main=page.locator(".workspace");
  await main.getByRole("button",{name:/^(系统管理|System)$/}).click();
  await expect(main.locator(".system-stats strong")).toHaveCount(4);
  await main.getByRole("button",{name:/检查环境|Check environment/}).click();
  await expect(main.locator("a[download='shotwright-diagnostics.json']")).toBeVisible();
  await expect(main.getByRole("button",{name:/健康检查|Check health/})).toBeVisible();
});
