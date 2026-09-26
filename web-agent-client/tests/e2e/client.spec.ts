import { expect, test } from "@playwright/test";
import { PROMPT_TEMPLATES } from "../../src/lib/prompt-templates";

const historyTest = process.env.E2E_REAL_BACKEND === "1" ? test : test.skip;

function apiPath(url: URL): string {
  return url.pathname.replace(/^\/api\/langgraph/, "") || "/";
}

test("four prompt shortcuts stay on one row and fill the complete prompt", async ({ page }) => {
  await page.addInitScript(() => {
    Object.assign(globalThis, { isTauri: true });
    Object.defineProperty(window, "__TAURI_INTERNALS__", {
      configurable: true,
      value: {
        invoke: async (command: string) => {
          if (command === "backend_status") {
            return {
              state: "running",
              apiUrl: "http://127.0.0.1:2024",
              projectRoot: "",
              message: "UI 验证模式",
            };
          }
          throw new Error(`未模拟 Tauri 命令：${command}`);
        },
        transformCallback: () => 0,
        unregisterCallback: () => undefined,
        convertFileSrc: (path: string) => path,
      },
    });
  });
  await page.goto("/");

  await expect(page.getByText("网页测试智能体专注自动化，可探索真实页面、规划测试用例、生成脚本，并自动调试修复失败，完成测试闭环。", { exact: true })).toBeVisible();
  const shortcuts = page.locator(".prompt-examples button");
  await expect(shortcuts).toHaveCount(4);
  await expect(shortcuts).toHaveText(PROMPT_TEMPLATES.map((template) => template.title));

  const boxes = await shortcuts.evaluateAll((buttons) =>
    buttons.map((button) => {
      const box = button.getBoundingClientRect();
      return { x: box.x, y: box.y, width: box.width, height: box.height };
    }),
  );
  expect(new Set(boxes.map((box) => Math.round(box.y))).size).toBe(1);
  expect(boxes.every((box) => box.width > 100 && box.height === 42)).toBe(true);

  const composer = page.getByRole("textbox", { name: "对话输入框" });
  for (const template of PROMPT_TEMPLATES) {
    await page.getByRole("button", { name: template.title, exact: true }).click();
    await expect(composer).toHaveValue(template.content);
  }

  await composer.fill("第一行");
  const oneLineHeight = (await composer.boundingBox())?.height ?? 0;
  await composer.fill("第一行\n第二行\n第三行");
  const threeLineHeight = (await composer.boundingBox())?.height ?? 0;
  await composer.fill("第一行\n第二行\n第三行\n第四行\n第五行\n第六行\n第七行");
  const overflowState = await composer.evaluate((element) => {
    const textarea = element as HTMLTextAreaElement;
    return {
      height: textarea.getBoundingClientRect().height,
      clientHeight: textarea.clientHeight,
      scrollHeight: textarea.scrollHeight,
      overflowY: getComputedStyle(textarea).overflowY,
    };
  });
  expect(threeLineHeight).toBeGreaterThan(oneLineHeight);
  expect(overflowState.height).toBeGreaterThan(threeLineHeight);
  expect(overflowState.scrollHeight).toBeGreaterThan(overflowState.clientHeight);
  expect(overflowState.overflowY).toBe("auto");

  await page.getByRole("button", { name: "plan+generator+healer", exact: true }).click();
  await expect.poll(() => composer.evaluate((element) => (element as HTMLTextAreaElement).scrollTop)).toBe(0);
});

test("ANSI backend logs render with selectable persistent themes", async ({ page }) => {
  const rawLog = "\u001b[32m[info]\u001b[0m UI ANSI 颜色验证";

  await page.addInitScript((log) => {
    Object.assign(globalThis, { isTauri: true });
    Object.defineProperty(window, "__TAURI_INTERNALS__", {
      configurable: true,
      value: {
        invoke: async (command: string) => {
          if (command === "backend_status") {
            return {
              state: "error",
              apiUrl: "http://127.0.0.1:2024",
              projectRoot: "",
              message: "UI 验证模式",
            };
          }
          if (command === "backend_log") return log;
          throw new Error(`未模拟 Tauri 命令：${command}`);
        },
        transformCallback: () => 0,
        unregisterCallback: () => undefined,
        convertFileSrc: (path: string) => path,
      },
    });
  }, rawLog);

  await page.goto("/");
  await page.getByTitle("查看后端日志").click();

  const viewer = page.getByRole("log", { name: "后端日志内容" });
  await expect(viewer).toBeVisible();
  await expect(viewer).not.toContainText("\u001b[");
  await expect(viewer.locator(".ansi-green-fg").first()).toBeVisible();

  const theme = page.getByRole("combobox", { name: "日志颜色主题" });
  const macColor = await viewer.locator(".ansi-green-fg").first().evaluate(
    (element) => getComputedStyle(element).color,
  );
  await theme.selectOption("light");
  const lightColor = await viewer.locator(".ansi-green-fg").first().evaluate(
    (element) => getComputedStyle(element).color,
  );
  expect(lightColor).not.toBe(macColor);
  expect(await page.evaluate(() => localStorage.getItem("web-test-agent.log-theme.v1"))).toBe("light");

  await theme.selectOption("macos");
});

test("H5 rejects a non-LangGraph service on the same-origin API", async ({ page }) => {
  await page.route("**/api/langgraph/info", async (route) => {
    await route.fulfill({
      json: { status: "ok", flags: {} },
      headers: { "access-control-allow-origin": "*" },
    });
  });

  await page.goto("/");

  await expect(page.getByText("端口冲突", { exact: true })).toBeVisible();
  await expect(page.getByText("当前 H5 地址未连接到有效的 LangGraph 服务。", { exact: true })).toBeVisible();
});

test("an idle new conversation does not enter a render loop", async ({ page }) => {
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await page.route("**/api/langgraph/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
    } else if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
    } else if (apiPath(url) === "/threads/search") {
      await route.fulfill({ headers, json: [] });
    } else {
      await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
    }
  });

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "开始一个测试任务" })).toBeVisible();
  await page.waitForTimeout(500);
  expect(consoleErrors.filter((message) => message.includes("Maximum update depth"))).toEqual([]);
});

test("settings edits stay in a draft until a successful save", async ({ page }) => {
  await page.addInitScript(() => {
    Object.assign(globalThis, { isTauri: true });
    localStorage.setItem(
      "web-test-agent.client-config.v1",
      JSON.stringify({ projectRoot: "/repo", backendPort: 2024 }),
    );
    Object.defineProperty(window, "__TAURI_INTERNALS__", {
      configurable: true,
      value: {
        invoke: async (command: string) => {
          if (command === "backend_status" || command === "restart_backend") {
            return {
              state: "running",
              apiUrl: "http://127.0.0.1:2024",
              projectRoot: "/repo",
              message: "UI 验证模式",
            };
          }
          throw new Error(`未模拟 Tauri 命令：${command}`);
        },
        transformCallback: () => 0,
        unregisterCallback: () => undefined,
        convertFileSrc: (path: string) => path,
      },
    });
  });

  await page.goto("/");
  await page.getByTitle("客户端设置").click();

  const port = page.getByLabel("后端端口");
  const save = page.getByRole("button", { name: "保存并重启" });
  await expect(port).toHaveValue("2024");
  await port.fill("70000");
  await expect(page.getByText("端口必须是 1024 到 65535 之间的整数")).toBeVisible();
  await expect(save).toBeDisabled();

  await port.fill("3030");
  await page.getByRole("button", { name: "取消", exact: true }).click();
  await page.getByTitle("客户端设置").click();
  await expect(page.getByLabel("后端端口")).toHaveValue("2024");
  await expect
    .poll(() =>
      page.evaluate(() => localStorage.getItem("web-test-agent.client-config.v1")),
    )
    .toBe(JSON.stringify({ projectRoot: "/repo", backendPort: 2024 }));
});

test("history titles fall back to messages and hydrate the selected conversation on demand", async ({ page }) => {
  let stateRequests = 0;
  let searchSelect: string[] = [];
  let searchExtract: Record<string, string> = {};
  const consoleErrors: string[] = [];
  const threadId = "history-detail-regression";
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };

  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });

  await page.route("**/api/langgraph/**", async (route) => {
    const url = new URL(route.request().url());
    if (route.request().method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }
    if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
      return;
    }
    if (apiPath(url) === "/threads/search") {
      const search = route.request().postDataJSON() as {
        select?: string[];
        extract?: Record<string, string>;
      };
      searchSelect = search.select ?? [];
      searchExtract = search.extract ?? {};
      await route.fulfill({
        headers,
        json: [
          {
            thread_id: threadId,
            created_at: "2026-07-17T08:00:00Z",
            updated_at: "2026-07-17T08:01:00Z",
            metadata: { graph_id: "web-autotest-agent" },
            status: "idle",
            extracted: {
              first_message: { id: "history-title", type: "human", content: "历史详情回归" },
            },
          },
        ],
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/state`) {
      stateRequests += 1;
      await new Promise((resolve) => setTimeout(resolve, 500));
      await route.fulfill({
        headers,
        json: {
          values: {
            display_messages: [
              { id: "human-history", type: "human", content: "历史问题正文" },
              { id: "ai-history", type: "ai", content: "历史回答正文" },
            ],
          },
          next: ["complete_params"],
          tasks: [{
            interrupts: [{
              value: {
                agent_type: "healer",
                missing_param: "project_name",
                question: "请提供自动化工程名称。",
              },
            }],
          }],
          checkpoint: { thread_id: threadId, checkpoint_ns: "", checkpoint_id: "checkpoint-1" },
          metadata: {},
          created_at: "2026-07-17T08:01:00Z",
          parent_checkpoint: null,
        },
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/runs`) {
      await route.fulfill({ headers, json: [] });
      return;
    }
    await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
  });
  await page.goto("/");
  await page.getByRole("button", { name: /历史详情回归/ }).click();

  await expect(page.getByLabel("正在加载对话")).toBeVisible();
  await expect(page.getByRole("textbox", { name: "对话输入框" })).toBeDisabled();
  await expect(page.getByText("历史问题正文", { exact: true })).toBeVisible();
  await expect(page.getByText("历史回答正文", { exact: true })).toBeVisible();
  await expect(page.getByRole("textbox", { name: "对话输入框" })).toBeEnabled();
  await expect.poll(() => stateRequests).toBe(1);
  await expect(page.getByText("请提供自动化工程名称。", { exact: true })).toBeVisible();
  expect(consoleErrors.filter((message) => message.includes("Maximum update depth"))).toEqual([]);
  expect(searchSelect).not.toContain("values");
  expect(searchSelect).not.toContain("interrupts");
  expect(searchExtract).toEqual({
    thread_title: "values.thread_title",
    first_message: "values.messages[0]",
  });
  await expect(page.getByText("历史回答正文", { exact: true })).toBeVisible();
});

test("Healer validation targets open the H5 artifact preview", async ({
  page,
}) => {
  const threadId = "artifact-path-links";
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };
  const validationTarget = "test_case/login/a_login.validation.spec.ts";
  const summary = `**Healer 阶段**
- 状态：成功
- 项目目录：\`/repo/web-agent/demo\`
- 调试目标脚本：共 1 个，\`test_case/login/a_login.spec.ts\`
- 实际变更文件：共 1 个，\`test_case/login/a_login.spec.ts\`
- 验证运行目标：共 1 个，\`${validationTarget}\`
- 脚本明细：共 1 条
- 调试对象 1：\`test_case/login/a_login.spec.ts\`，覆盖标题 \`登录流程\`
- 下一阶段建议输入：如需继续复测或追加修复，可继续提供 \`test_case/login/a_login.spec.ts\`。`;

  await page.route("**/api/langgraph/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }
    if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
      return;
    }
    if (apiPath(url) === "/threads/search") {
      await route.fulfill({
        headers,
        json: [
          {
            thread_id: threadId,
            created_at: "2026-07-17T08:00:00Z",
            updated_at: "2026-07-17T08:01:00Z",
            metadata: { graph_id: "web-autotest-agent", thread_title: "产物链接验证" },
            status: "idle",
            values: { display_messages: [{ id: "summary", type: "ai", content: summary }] },
          },
        ],
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/state`) {
      await route.fulfill({
        headers,
        json: {
          values: { display_messages: [{ id: "summary", type: "ai", content: summary }] },
          next: [],
          tasks: [],
          checkpoint: { thread_id: threadId, checkpoint_ns: "", checkpoint_id: "checkpoint-1" },
          metadata: {},
          created_at: "2026-07-17T08:01:00Z",
          parent_checkpoint: null,
        },
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/runs`) {
      await route.fulfill({ headers, json: [] });
      return;
    }
    await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
  });
  await page.context().route("**/api/artifacts/preview?**", async (route) => {
    await route.fulfill({
      contentType: "text/html",
      body: "<!doctype html><title>产物预览</title>",
    });
  });

  await page.goto("/");
  await page.getByRole("button", { name: /产物链接验证/ }).click();

  const links = page.locator(".artifact-path-link");
  await expect(links).toHaveCount(5);
  const validationTargetLink = page.getByRole("button", {
    name: `预览文件 ${validationTarget}`,
  });
  await expect(validationTargetLink).toBeVisible();

  const popupPromise = page.waitForEvent("popup");
  await validationTargetLink.click();
  const popup = await popupPromise;
  await expect.poll(() => popup.url()).toContain("/api/artifacts/preview");
  const target = new URL(popup.url());
  expect(target.pathname).toBe("/api/artifacts/preview");
  expect(target.searchParams.get("path")).toBe(validationTarget);
  expect(target.searchParams.get("base_dir")).toBe("/repo/web-agent/demo");
});

test("a partial cancellation failure remains visible and keeps the run active", async ({ page }) => {
  const threadId = "cancel-failure-thread";
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };
  const cancellationTargets: string[] = [];

  await page.route("**/api/langgraph/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }
    if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
      return;
    }
    if (apiPath(url) === "/threads/search") {
      await route.fulfill({
        headers,
        json: [
          {
            thread_id: threadId,
            created_at: "2026-07-17T08:00:00Z",
            updated_at: "2026-07-17T08:01:00Z",
            metadata: { graph_id: "web-autotest-agent", thread_title: "取消失败回归" },
            status: "busy",
          },
        ],
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/state`) {
      await route.fulfill({
        headers,
        json: {
          values: { display_messages: [] },
          next: [],
          tasks: [],
          checkpoint: { thread_id: threadId, checkpoint_ns: "", checkpoint_id: "checkpoint-1" },
          metadata: {},
          created_at: "2026-07-17T08:01:00Z",
          parent_checkpoint: null,
        },
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/runs` && request.method() === "GET") {
      await route.fulfill({
        headers,
        json: url.searchParams.get("status") === "running"
          ? [{ run_id: "run-ok" }, { run_id: "run-fail" }]
          : [],
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/runs/run-ok/stream`) {
      await route.fulfill({
        headers: {
          "access-control-allow-origin": "*",
          "content-type": "text/event-stream",
        },
        body: "",
      });
      return;
    }
    if (apiPath(url).endsWith("/cancel") && request.method() === "POST") {
      cancellationTargets.push(apiPath(url));
      if (apiPath(url).includes("run-fail")) {
        await route.fulfill({ status: 500, headers, json: { detail: "取消被拒绝" } });
      } else {
        await route.fulfill({ headers, json: null });
      }
      return;
    }
    await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
  });

  await page.goto("/");
  await page.getByRole("button", { name: /取消失败回归/ }).click();
  const cancel = page.getByRole("button", { name: "取消任务" });
  await expect(cancel).toBeVisible();
  await cancel.click();

  await expect(page.getByRole("alert")).toContainText("1/2 个运行取消失败");
  await expect(cancel).toBeVisible();
  expect([...new Set(cancellationTargets)].sort()).toEqual([
    `/threads/${threadId}/runs/run-fail/cancel`,
    `/threads/${threadId}/runs/run-ok/cancel`,
  ]);
});

test("a failed stream rejoin is retried and clears its recovery notice", async ({ page }) => {
  const threadId = "reconnect-retry-thread";
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };
  let joinAttempts = 0;

  await page.route("**/api/langgraph/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }
    if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
      return;
    }
    if (apiPath(url) === "/threads/search") {
      await route.fulfill({
        headers,
        json: [
          {
            thread_id: threadId,
            created_at: "2026-07-17T08:00:00Z",
            updated_at: "2026-07-17T08:01:00Z",
            metadata: { graph_id: "web-autotest-agent", thread_title: "恢复重试回归" },
            status: "busy",
          },
        ],
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/state`) {
      await route.fulfill({
        headers,
        json: {
          values: { display_messages: [] },
          next: [],
          tasks: [],
          checkpoint: { thread_id: threadId, checkpoint_ns: "", checkpoint_id: "checkpoint-1" },
          metadata: {},
          created_at: "2026-07-17T08:01:00Z",
          parent_checkpoint: null,
        },
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/runs` && request.method() === "GET") {
      await route.fulfill({
        headers,
        json: url.searchParams.get("status") === "running" ? [{ run_id: "run-retry" }] : [],
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/runs/run-retry/stream`) {
      joinAttempts += 1;
      if (joinAttempts <= 2) {
        await route.fulfill({ status: 500, headers, json: { detail: "temporary failure" } });
      } else {
        await route.fulfill({
          headers: {
            "access-control-allow-origin": "*",
            "content-type": "text/event-stream",
          },
          body: "",
        });
      }
      return;
    }
    await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
  });

  await page.goto("/");
  await page.getByRole("button", { name: /恢复重试回归/ }).click();

  await expect(page.getByRole("alert")).toContainText("恢复执行流失败，将自动重试", {
    timeout: 10_000,
  });
  await expect.poll(() => joinAttempts, { timeout: 15_000 }).toBeGreaterThanOrEqual(3);
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("a late error from thread A does not leak into selected thread B", async ({ page }) => {
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };
  let joinStarted = false;

  await page.route("**/api/langgraph/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }
    if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
      return;
    }
    if (apiPath(url) === "/threads/search") {
      await route.fulfill({
        headers,
        json: [
          {
            thread_id: "thread-a",
            created_at: "2026-07-17T08:00:00Z",
            updated_at: "2026-07-17T08:02:00Z",
            metadata: { graph_id: "web-autotest-agent", thread_title: "会话 A" },
            status: "busy",
          },
          {
            thread_id: "thread-b",
            created_at: "2026-07-17T08:00:00Z",
            updated_at: "2026-07-17T08:01:00Z",
            metadata: { graph_id: "web-autotest-agent", thread_title: "会话 B" },
            status: "idle",
          },
        ],
      });
      return;
    }
    if (/\/threads\/thread-[ab]\/state$/.test(apiPath(url))) {
      const selectedId = apiPath(url).includes("thread-a") ? "thread-a" : "thread-b";
      await route.fulfill({
        headers,
        json: {
          values: { display_messages: [] },
          next: [],
          tasks: [],
          checkpoint: { thread_id: selectedId, checkpoint_ns: "", checkpoint_id: "checkpoint-1" },
          metadata: {},
          created_at: "2026-07-17T08:01:00Z",
          parent_checkpoint: null,
        },
      });
      return;
    }
    if (apiPath(url) === "/threads/thread-a/runs" && request.method() === "GET") {
      await route.fulfill({
        headers,
        json: url.searchParams.get("status") === "running" ? [{ run_id: "run-a" }] : [],
      });
      return;
    }
    if (apiPath(url) === "/threads/thread-b/runs" && request.method() === "GET") {
      await route.fulfill({ headers, json: [] });
      return;
    }
    if (apiPath(url) === "/threads/thread-a/runs/run-a/stream") {
      joinStarted = true;
      await new Promise((resolve) => setTimeout(resolve, 700));
      await route.fulfill({ status: 500, headers, json: { detail: "late A failure" } });
      return;
    }
    await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
  });

  await page.goto("/");
  await page.getByRole("button", { name: /会话 A/ }).click();
  await expect.poll(() => joinStarted).toBe(true);
  await page.getByRole("button", { name: /会话 B/ }).click();

  await expect(page.locator(".conversation-heading strong")).toHaveText("会话 B");
  await expect(page.getByRole("button", { name: "取消任务" })).toHaveCount(0);
  await page.waitForTimeout(1_000);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(page.locator(".conversation-heading span")).toHaveText("Web 自动化测试 Agent");
});

test("a late new-thread submit failure does not pull thread B back into thread A", async ({ page }) => {
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };
  let threadCreateStarted = false;

  await page.route("**/api/langgraph/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }
    if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
      return;
    }
    if (apiPath(url) === "/threads/search") {
      await route.fulfill({
        headers,
        json: [
          {
            thread_id: "thread-b",
            created_at: "2026-07-17T08:00:00Z",
            updated_at: "2026-07-17T08:01:00Z",
            metadata: { graph_id: "web-autotest-agent", thread_title: "提交会话 B" },
            status: "idle",
          },
        ],
      });
      return;
    }
    if (apiPath(url) === "/threads/thread-b/state") {
      await route.fulfill({
        headers,
        json: {
          values: { display_messages: [] },
          next: [],
          tasks: [],
          checkpoint: { thread_id: "thread-b", checkpoint_ns: "", checkpoint_id: "checkpoint-1" },
          metadata: {},
          created_at: "2026-07-17T08:01:00Z",
          parent_checkpoint: null,
        },
      });
      return;
    }
    if (apiPath(url) === "/threads/thread-b/runs" && request.method() === "GET") {
      await route.fulfill({ headers, json: [] });
      return;
    }
    if (apiPath(url) === "/threads" && request.method() === "POST") {
      threadCreateStarted = true;
      await new Promise((resolve) => setTimeout(resolve, 700));
      await route.fulfill({ headers, json: { thread_id: "thread-a" } });
      return;
    }
    if (apiPath(url) === "/threads/thread-a/runs/stream" && request.method() === "POST") {
      await route.fulfill({ status: 400, headers, json: { detail: "late A submit failure" } });
      return;
    }
    await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
  });

  await page.goto("/");
  const composer = page.getByRole("textbox", { name: "对话输入框" });
  await composer.fill("只属于新会话 A 的失败输入");
  await page.getByTitle("发送").click();
  await expect.poll(() => threadCreateStarted).toBe(true);
  await page.getByRole("button", { name: /提交会话 B/ }).click();

  await expect(page.locator(".conversation-heading strong")).toHaveText("提交会话 B");
  await page.waitForTimeout(1_200);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(composer).toHaveValue("");
  await expect(page.locator(".conversation-heading span")).toHaveText("Web 自动化测试 Agent");
});

test("thread B completes while thread A is still streaming", async ({ page }) => {
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };
  let aJoinStarted = false;
  let bStreamStarted = false;
  let bFinished = false;
  let releaseA: (() => void) | undefined;
  const aGate = new Promise<void>((resolve) => {
    releaseA = resolve;
  });

  await page.route("**/api/langgraph/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }
    if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
      return;
    }
    if (apiPath(url) === "/threads/search") {
      await route.fulfill({
        headers,
        json: [
          {
            thread_id: "parallel-a",
            created_at: "2026-08-30T08:00:00Z",
            updated_at: "2026-08-30T08:02:00Z",
            metadata: { graph_id: "web-autotest-agent", thread_title: "后台任务 A" },
            status: "busy",
          },
          {
            thread_id: "parallel-b",
            created_at: "2026-08-30T08:00:00Z",
            updated_at: "2026-08-30T08:01:00Z",
            metadata: { graph_id: "web-autotest-agent", thread_title: "历史会话 B" },
            status: bFinished ? "idle" : "idle",
          },
        ],
      });
      return;
    }
    if (apiPath(url) === "/threads/parallel-a/state") {
      await route.fulfill({
        headers,
        json: {
          values: { display_messages: [{ id: "a-human", type: "human", content: "执行耗时任务 A" }] },
          next: [],
          tasks: [],
          checkpoint: { thread_id: "parallel-a", checkpoint_ns: "", checkpoint_id: "a-checkpoint" },
          metadata: {},
          created_at: "2026-08-30T08:00:00Z",
          parent_checkpoint: null,
        },
      });
      return;
    }
    if (apiPath(url) === "/threads/parallel-b/state") {
      await route.fulfill({
        headers,
        json: {
          values: bFinished
            ? {
                thread_title: "B 会话即时回复",
                display_messages: [
                  { id: "b-human", type: "human", content: "请回复 B" },
                  { id: "b-ai", type: "ai", content: "B 已在 A 完成前返回" },
                ],
              }
            : { display_messages: [] },
          next: [],
          tasks: [],
          checkpoint: { thread_id: "parallel-b", checkpoint_ns: "", checkpoint_id: "b-checkpoint" },
          metadata: {},
          created_at: "2026-08-30T08:01:00Z",
          parent_checkpoint: null,
        },
      });
      return;
    }
    if (apiPath(url) === "/threads/parallel-a/runs" && request.method() === "GET") {
      await route.fulfill({
        headers,
        json: url.searchParams.get("status") === "running" ? [{ run_id: "run-a" }] : [],
      });
      return;
    }
    if (apiPath(url) === "/threads/parallel-b/runs" && request.method() === "GET") {
      await route.fulfill({ headers, json: [] });
      return;
    }
    if (apiPath(url) === "/threads/parallel-a/runs/run-a/stream") {
      aJoinStarted = true;
      await aGate;
      await route.fulfill({
        headers: { ...headers, "content-type": "text/event-stream" },
        body: "",
      });
      return;
    }
    if (apiPath(url) === "/threads/parallel-b/runs/stream" && request.method() === "POST") {
      bStreamStarted = true;
      bFinished = true;
      await route.fulfill({
        headers: {
          ...headers,
          "access-control-expose-headers": "Content-Location",
          "content-location": "/threads/parallel-b/runs/run-b",
          "content-type": "text/event-stream",
        },
        body: `event: values\ndata: ${JSON.stringify({
          thread_title: "B 会话即时回复",
          display_messages: [
            { id: "b-human", type: "human", content: "请回复 B" },
            { id: "b-ai", type: "ai", content: "B 已在 A 完成前返回" },
          ],
          __interrupt__: [],
        })}\n\n`,
      });
      return;
    }
    await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
  });

  await page.goto("/");
  await page.getByRole("button", { name: /后台任务 A/ }).click();
  await expect.poll(() => aJoinStarted).toBe(true);
  await page.getByRole("button", { name: /历史会话 B/ }).click();
  const composer = page.getByRole("textbox", { name: "对话输入框" });
  await composer.fill("请回复 B");
  await page.getByTitle("发送").click();

  await expect.poll(() => bStreamStarted).toBe(true);
  await expect(page.getByText("B 已在 A 完成前返回", { exact: true })).toBeVisible();
  await expect(page.locator(".conversation-heading strong")).toHaveText("B 会话即时回复");
  await expect(page.getByText("需要补充信息", { exact: true })).toHaveCount(0);
  expect(aJoinStarted).toBe(true);
  releaseA?.();
});

test("visible legacy titles are model-backfilled and persisted", async ({ page }) => {
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };
  let patchedMetadata: Record<string, unknown> | undefined;
  let searchRequests = 0;
  let backfillRequests = 0;

  await page.route("**/api/langgraph/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }
    if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
      return;
    }
    if (apiPath(url) === "/threads/search") {
      searchRequests += 1;
      await route.fulfill({
        headers,
        json: [{
          thread_id: "legacy-title-thread",
          created_at: "2026-08-30T08:00:00Z",
          updated_at: "2026-08-30T08:01:00Z",
          metadata: { graph_id: "web-autotest-agent", thread_title: "请帮我生成很长很长的登录页面自动化测试" },
          status: "idle",
          extracted: {
            first_message: { type: "human", content: "请为后台登录流程生成完整的自动化测试计划和脚本" },
          },
        }],
      });
      return;
    }
    if (apiPath(url) === "/runs/wait" && request.method() === "POST") {
      backfillRequests += 1;
      // 历史列表会在 5 秒后刷新；回填不应因列表刷新而被 abort。
      await new Promise((resolve) => setTimeout(resolve, 5_200));
      await route.fulfill({ headers, json: { thread_title: "后台登录自动化" } });
      return;
    }
    if (apiPath(url) === "/threads/legacy-title-thread" && request.method() === "PATCH") {
      patchedMetadata = (request.postDataJSON() as { metadata?: Record<string, unknown> }).metadata;
      await route.fulfill({ headers, json: null });
      return;
    }
    await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
  });

  await page.goto("/");
  await expect(page.getByRole("button", { name: /后台登录自动化/ })).toBeVisible();
  await expect.poll(() => patchedMetadata).toMatchObject({
    graph_id: "web-autotest-agent",
    thread_title: "后台登录自动化",
    thread_title_source: "model-v1",
  });
  expect(searchRequests).toBeGreaterThanOrEqual(2);
  expect(backfillRequests).toBe(1);
});

test("scheduled run conversations are visible and read only", async ({ page }) => {
  const threadId = "scheduled-monitor-thread";
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };
  await page.route("**/api/langgraph/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
    } else if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
    } else if (apiPath(url) === "/threads/search") {
      await route.fulfill({
        headers,
        json: [{
          thread_id: threadId,
          created_at: "2026-08-30T08:00:00Z",
          updated_at: "2026-08-30T08:01:00Z",
          metadata: {
            graph_id: "web-autotest-agent",
            run_graph_id: "web-autotest-scheduled-run",
            thread_title: "定时测试：demo/daily",
            thread_title_source: "scheduler-v1",
            readonly: true,
            thread_type: "scheduled_run",
          },
          status: "busy",
        }],
      });
    } else if (apiPath(url) === `/threads/${threadId}/state`) {
      await route.fulfill({
        headers,
        json: {
          values: {
            display_messages: [{
              id: "scheduled-final",
              type: "ai",
              content: "定时测试分析报告已生成。",
            }],
          },
          next: [],
          tasks: [],
          checkpoint: { thread_id: threadId, checkpoint_ns: "", checkpoint_id: "scheduled-checkpoint" },
          metadata: {},
          created_at: "2026-08-30T08:01:00Z",
          parent_checkpoint: null,
        },
      });
    } else if (apiPath(url) === `/threads/${threadId}/runs`) {
      await route.fulfill({ headers, json: [] });
    } else {
      await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
    }
  });

  await page.goto("/");
  await page.getByRole("button", { name: /定时测试：demo\/daily/ }).click();
  await expect(page.getByText("定时测试分析报告已生成。", { exact: true })).toBeVisible();
  await expect(page.locator(".conversation-heading span")).toHaveText("定时任务自动执行中");
  await expect(page.getByRole("textbox", { name: "对话输入框" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "取消任务" })).toHaveCount(0);
});

test("long timelines load older turns without losing the anchor and can return to latest", async ({ page }) => {
  const threadId = "long-timeline-thread";
  const headers = {
    "access-control-allow-origin": "*",
    "content-type": "application/json",
  };
  const displayMessages = Array.from({ length: 70 }, (_, index) => [
    { id: `human-${index}`, type: "human", content: `历史问题 ${index}` },
    { id: `ai-${index}`, type: "ai", content: `历史回答 ${index}` },
  ]).flat();

  await page.route("**/api/langgraph/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }
    if (apiPath(url) === "/info") {
      await route.fulfill({
        headers,
        json: { langgraph_py_version: "1.1.9", flags: { assistants: true } },
      });
      return;
    }
    if (apiPath(url) === "/threads/search") {
      await route.fulfill({
        headers,
        json: [{
          thread_id: threadId,
          created_at: "2026-08-30T08:00:00Z",
          updated_at: "2026-08-30T08:01:00Z",
          metadata: { graph_id: "web-autotest-agent", thread_title: "长对话滚动回归" },
          status: "idle",
        }],
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/state`) {
      await route.fulfill({
        headers,
        json: {
          values: { display_messages: displayMessages },
          next: [],
          tasks: [],
          checkpoint: { thread_id: threadId, checkpoint_ns: "", checkpoint_id: "checkpoint-long" },
          metadata: {},
          created_at: "2026-08-30T08:01:00Z",
          parent_checkpoint: null,
        },
      });
      return;
    }
    if (apiPath(url) === `/threads/${threadId}/runs`) {
      await route.fulfill({ headers, json: [] });
      return;
    }
    await route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
  });

  await page.goto("/");
  await page.getByRole("button", { name: /长对话滚动回归/ }).click();
  const turns = page.locator(".timeline-turn");
  await expect(turns).toHaveCount(20);
  const viewport = page.getByLabel("对话消息");
  await viewport.evaluate((element) => {
    element.scrollTop = 0;
    element.dispatchEvent(new Event("scroll"));
  });
  await expect(turns).toHaveCount(40);
  await viewport.evaluate((element) => {
    element.scrollTop = 0;
    element.dispatchEvent(new Event("scroll"));
  });
  await expect(turns).toHaveCount(60);
  await viewport.evaluate((element) => {
    element.scrollTop = 0;
    element.dispatchEvent(new Event("scroll"));
  });
  await expect(turns).toHaveCount(70);
  await expect.poll(() => viewport.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);

  await viewport.evaluate((element) => {
    element.scrollTop = Math.max(1, element.scrollHeight - element.clientHeight - 300);
    element.dispatchEvent(new Event("scroll"));
  });
  const latest = page.getByRole("button", { name: "回到最新消息" });
  await expect(latest).toBeVisible();
  await latest.click();
  await expect.poll(() => viewport.evaluate((element) => (
    element.scrollHeight - element.clientHeight - element.scrollTop
  ))).toBeLessThanOrEqual(1);
});

historyTest("a selected historical conversation can continue", async ({ page, request }, testInfo) => {
  test.setTimeout(240_000);
  page.setDefaultTimeout(15_000);
  const title = `历史续聊回归 ${Date.now()}`;
  // 每次创建独立旧格式会话，避免测试依赖或修改使用者原有的历史记录。
  const created = await request.post("/api/langgraph/threads", {
    data: {
      metadata: { graph_id: "web-autotest-agent", responses_migration_probe: true },
      supersteps: [{ updates: [{ as_node: "__start__", values: {
        thread_title: title,
        messages: [
          { type: "human", id: "old-human", content: title },
          { type: "ai", id: "old-call", content: "", tool_calls: [
            { id: "old-call-id", name: "browser_snapshot", args: {}, type: "tool_call" },
          ] },
          { type: "tool", id: "old-tool", tool_call_id: "old-call-id", content: "旧页面检查已完成" },
          { type: "ai", id: "old-answer", content: "已完成页面检查。" },
        ],
      } }] }],
    },
  });
  expect(created.ok()).toBeTruthy();
  const { thread_id: threadId } = await created.json();
  try {
    // 列表只暴露本测试的会话，防止客户端触发其他历史标题的自动回填。
    await page.route("**/api/langgraph/threads/search", async (route) => {
      const response = await route.fetch();
      const threads = await response.json();
      await route.fulfill({ response, json: threads.filter((thread: { thread_id: string }) => thread.thread_id === threadId) });
    });
    await page.goto("/");
    await expect(page.getByText("已连接", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: new RegExp(title) }).click();
    await expect(page.locator(".conversation-heading strong")).toHaveText(title);

    const verificationToken = `UI 历史续聊验证 ${Date.now()}`;
    await page.getByRole("textbox", { name: "对话输入框" }).fill(`请只回复“${verificationToken}”，不要调用工具。`);
    await page.getByTitle("发送").click();
    const answer = page.locator(".timeline-ai .message-content").filter({ hasText: verificationToken });
    await expect(answer).toBeVisible({ timeout: 180_000 });
    await expect(answer).not.toContainText("encrypted_content");
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "取消任务" })).toHaveCount(0);
    await expect(page.locator(".thread-item.selected .thread-copy span")).not.toHaveText("正在运行");
    await page.screenshot({ path: testInfo.outputPath("responses-history-desktop.png") });
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.locator(".sidebar")).not.toBeInViewport();
    await expect(answer).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("responses-history-mobile.png") });
  } finally {
    const removed = await request.delete(`/api/langgraph/threads/${threadId}`);
    expect(removed.ok()).toBeTruthy();
  }
});
