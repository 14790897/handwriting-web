const fs = require("fs");
const path = require("path");
const { test, expect, openHome, setNumber } = require("./fixtures");

const SAMPLE_PAGE = path.join(__dirname, "..", "fixtures", "sample-page.png");
const SAMPLE_FONT = path.join(__dirname, "..", "..", "backend", "font_assets", "云烟体.ttf");

// Playwright 的 trace 文件是懒创建的：短用例没产生 trace 事件时，context.close 会去合并
// 一个不存在的文件并抛 ENOENT（microsoft/playwright#31437 的同类问题，1.63 仍能复现）。
// 这组用例只调页面内工具，容易踩到；关掉 trace，失败时仍有截图和 error-context。
test.use({ trace: "off" });

// 应用通过官方 @w3c/webmcp-polyfill 安装 document.modelContext；
// E2E 直接使用这个真实安装结果，不再注入 mock。
async function waitForTools(page) {
  await expect
    .poll(() =>
      page.evaluate(async () => {
        if (!document.modelContext || typeof document.modelContext.getTools !== "function") {
          return 0;
        }
        return (await document.modelContext.getTools()).length;
      })
    )
    .toBe(4);
}

function callTool(page, name, input) {
  return page.evaluate(
    async ({ toolName, args }) => {
      const tools = await document.modelContext.getTools();
      const tool = tools.find((item) => item.name === toolName);
      if (!tool) throw new Error(`tool not found: ${toolName}`);
      return JSON.parse(await document.modelContext.executeTool(tool, args));
    },
    { toolName: name, args: input }
  );
}

// 先发起一次会被取消的生成，用来建立 3 秒冷却；后续调用可以稳定地落在冷却窗口里
async function establishCooldown(page) {
  await page.evaluate(async () => {
    const tools = await document.modelContext.getTools();
    const tool = tools.find((item) => item.name === "handwriting_generate");
    window.__firstAbort = new AbortController();
    window.__firstPromise = document.modelContext
      .executeTool(
        tool,
        {
          text: "第一次",
          width: 400,
          height: 300,
          font_size: 40,
          line_spacing: 60,
          margin_top: 20,
          margin_bottom: 20,
          margin_left: 20,
          margin_right: 20,
        },
        { signal: window.__firstAbort.signal }
      )
      .catch(() => null);
  });
  await expect(page.getByTestId("message-upload")).toBeVisible();
  await page.evaluate(() => window.__firstAbort.abort());
  await page.evaluate(() => window.__firstPromise);
}

test.describe("WebMCP 工具", () => {

  test("注册四个工具，并能读取字体与设置", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);

    const names = await page.evaluate(async () =>
      (await document.modelContext.getTools()).map((tool) => tool.name)
    );
    expect(names.sort()).toEqual([
      "handwriting_generate",
      "handwriting_get_settings",
      "handwriting_list_fonts",
      "handwriting_set_settings",
    ]);

    const fonts = await callTool(page, "handwriting_list_fonts", {});
    expect(fonts.status).toBe("success");
    expect(fonts.count).toBeGreaterThan(0);
    expect(fonts.fonts).toContain(fonts.selected);

    const before = await callTool(page, "handwriting_get_settings", {});
    expect(before.status).toBe("success");
    expect(before.settings.font).toBe(fonts.selected);
    expect(before.page_limit).toBeNull();
  });

  test("set_settings 同步到页面控件，非法字体返回结构化错误", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);

    const updated = await callTool(page, "handwriting_set_settings", {
      font_size: 66,
      line_spacing: 88,
      margin_top: 33,
      underlined: false,
    });
    expect(updated.status).toBe("success");
    expect(updated.settings.font_size).toBe(66);
    expect(updated.settings.line_spacing).toBe(88);
    expect(updated.settings.margin_top).toBe(33);
    expect(updated.settings.underlined).toBe(false);

    await expect(page.getByTestId("font-size-input")).toHaveValue("66");
    await expect(page.getByTestId("line-spacing-input")).toHaveValue("88");
    await expect(page.getByTestId("margin-top-input")).toHaveValue("33");

    const invalid = await callTool(page, "handwriting_set_settings", {
      font: "不存在的字体.ttf",
    });
    expect(invalid.status).toBe("error");
    expect(invalid.error_code).toBe("unknown_font");
  });

  test("generate 用工具参数生成真实图片并更新页面预览", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);

    const result = await callTool(page, "handwriting_generate", {
      text: "你好世界",
      width: 400,
      height: 300,
      font_size: 40,
      line_spacing: 60,
      margin_top: 20,
      margin_bottom: 20,
      margin_left: 20,
      margin_right: 20,
      image_max_width: 400,
    });

    expect(result.status).toBe("success");
    expect(result.task_id).toBeTruthy();
    expect(result.preview_only).toBe(true);
    expect(result.image_data_url).toMatch(/^data:image\/(png|jpeg);base64,/);
    expect(result.image_width).toBe(400);
    expect(result.source_width).toBe(400);

    await expect(page.getByTestId("text-input")).toHaveValue("你好世界");
    await expect(page.getByTestId("message-info")).toBeVisible();
    const image = page.getByTestId("preview-image");
    await expect(image).toHaveAttribute("src", /^(blob:|data:image\/png)/);
    await expect
      .poll(() => image.evaluate((el) => el.naturalWidth), { timeout: 30_000 })
      .toBeGreaterThan(0);
  });

  test("超过 image_max_width 时等比缩小并改用 JPEG", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);

    const result = await callTool(page, "handwriting_generate", {
      text: "缩放测试",
      width: 400,
      height: 300,
      font_size: 40,
      line_spacing: 60,
      margin_top: 20,
      margin_bottom: 20,
      margin_left: 20,
      margin_right: 20,
      image_max_width: 200,
    });

    expect(result.status).toBe("success");
    expect(result.image_resized).toBe(true);
    expect(result.source_width).toBe(400);
    expect(result.image_width).toBe(200);
    expect(result.image_height).toBe(150);
    expect(result.image_mime_type).toBe("image/jpeg");
    expect(result.image_data_url).toMatch(/^data:image\/jpeg;base64,/);
  });

  test("清空边距按 0 提交，不会让后端解析失败", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);
    await page.getByTestId("margin-top-input").fill("");
    await page.getByTestId("margin-bottom-input").fill("");
    await page.getByTestId("margin-left-input").fill("");
    await page.getByTestId("margin-right-input").fill("");

    const result = await callTool(page, "handwriting_generate", {
      text: "边距",
      width: 400,
      height: 300,
      font_size: 40,
      line_spacing: 60,
    });

    expect(result.status).toBe("success");
    expect(result.settings.margin_top).toBe(0);
    expect(result.settings.margin_left).toBe(0);
  });

  test("text 为空时返回结构化错误，不发起生成", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);

    let requested = false;
    await page.route("**/api/generate_handwriting", (route) => {
      requested = true;
      return route.abort();
    });

    const result = await callTool(page, "handwriting_generate", { text: "   " });
    expect(result.status).toBe("error");
    expect(result.error_code).toBe("empty_text");
    expect(requested).toBe(false);
  });

  test("AbortSignal 已中止时返回 cancelled，不发起生成也不留下进度提示", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);

    let requested = false;
    await page.route("**/api/generate_handwriting", (route) => {
      requested = true;
      return route.abort();
    });

    const result = await page.evaluate(async () => {
      const tools = await document.modelContext.getTools();
      const tool = tools.find((item) => item.name === "handwriting_generate");
      const controller = new AbortController();
      controller.abort();
      try {
        await document.modelContext.executeTool(
          tool,
          { text: "取消测试" },
          { signal: controller.signal }
        );
        return { rejected: false };
      } catch (error) {
        return { rejected: true, name: error.name };
      }
    });

    expect(result.rejected).toBe(true);
    expect(result.name).toBe("AbortError");
    expect(requested).toBe(false);
    await expect(page.getByTestId("message-upload")).toHaveCount(0);
  });

  test("生成过程中取消会返回 cancelled，并关闭进度提示与 toast", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);

    let releaseRequest = null;
    await page.route("**/api/generate_handwriting", async (route) => {
      // 挂住提交请求，给测试留出「生成中」窗口；取消后 axios 会先断开
      await new Promise((resolve) => {
        releaseRequest = resolve;
      });
      await route.abort().catch(() => {});
    });

    await page.evaluate(async () => {
      const tools = await document.modelContext.getTools();
      const tool = tools.find((item) => item.name === "handwriting_generate");
      window.__abort = new AbortController();
      window.__executePromise = document.modelContext.executeTool(
        tool,
        {
          text: "取消测试",
          width: 400,
          height: 300,
          font_size: 40,
          line_spacing: 60,
          margin_top: 20,
          margin_bottom: 20,
          margin_left: 20,
          margin_right: 20,
        },
        { signal: window.__abort.signal }
      );
    });

    try {
      await expect(page.getByTestId("message-upload")).toBeVisible();
      await expect(page.getByTestId("app-toast")).toBeVisible();

      const outcome = await page.evaluate(async () => {
        window.__abort.abort();
        try {
          await window.__executePromise;
          return { rejected: false };
        } catch (error) {
          return { rejected: true, name: error.name };
        }
      });

      expect(outcome.rejected).toBe(true);
      expect(outcome.name).toBe("AbortError");
      await expect(page.getByTestId("message-upload")).toHaveCount(0);
      await expect(page.getByTestId("app-toast")).toHaveCount(0);
    } finally {
      if (releaseRequest) releaseRequest();
    }
  });

  test("已选背景图时拒绝设置显式宽高", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);

    await page.getByTestId("background-image-input").setInputFiles(SAMPLE_PAGE);
    const cancel = page.getByRole("button", { name: "取消" });
    await expect(cancel).toBeVisible();
    await cancel.click();

    // 工具读取到的背景图尺寸必须和页面预览图一致，页数估算才能用对页面大小
    await expect
      .poll(() => page.getByTestId("preview-image").evaluate((el) => el.naturalWidth))
      .toBeGreaterThan(0);
    const previewSize = await page.getByTestId("preview-image").evaluate((el) => ({
      width: el.naturalWidth,
      height: el.naturalHeight,
    }));
    await expect
      .poll(async () => {
        const settings = await callTool(page, "handwriting_get_settings", {});
        return settings.settings.background_image;
      })
      .toEqual({ name: "sample-page.png", width: previewSize.width, height: previewSize.height });

    const result = await callTool(page, "handwriting_set_settings", {
      width: 400,
      height: 300,
    });
    expect(result.status).toBe("error");
    expect(result.error_code).toBe("background_image_active");
  });

  test("背景图解码未完成时，生成会等尺寸就绪", async ({ page }) => {
    await page.addInitScript(() => {
      const original = window.createImageBitmap.bind(window);
      window.createImageBitmap = async (...args) => {
        await new Promise((resolve) => setTimeout(resolve, 800));
        return original(...args);
      };
    });
    await openHome(page);
    await waitForTools(page);
    await page.getByTestId("clear-dimensions-btn").click();
    await page.getByTestId("background-image-input").setInputFiles(SAMPLE_PAGE);
    const cancel = page.getByRole("button", { name: "取消" });
    await expect(cancel).toBeVisible();
    await cancel.click();

    const result = await callTool(page, "handwriting_generate", { text: "字" });
    expect(result.status).toBe("success");
    expect(result.settings.background_image.width).toBeGreaterThan(0);
    expect(result.settings.background_image.height).toBeGreaterThan(0);
  });

  test("背景图解码等待期间改坏字号/行距，提交前会被拦截", async ({ page }) => {
    await page.addInitScript(() => {
      const original = window.createImageBitmap.bind(window);
      let calls = 0;
      window.createImageBitmap = (...args) => {
        calls += 1;
        if (calls === 1) return original(...args);
        return new Promise((resolve, reject) => {
          window.__resolveBgDecode = () => original(...args).then(resolve, reject);
        });
      };
    });
    await openHome(page);
    await waitForTools(page);
    await establishCooldown(page);
    await page.getByTestId("clear-dimensions-btn").click();

    const buffer = fs.readFileSync(SAMPLE_PAGE);
    await page.getByTestId("background-image-input").setInputFiles({
      name: "bg-a.png",
      mimeType: "image/png",
      buffer,
    });
    const cancelA = page.getByRole("button", { name: "取消" });
    await expect(cancelA).toBeVisible();
    await cancelA.click();

    let requested = false;
    await page.route("**/api/generate_handwriting", (route) => {
      requested = true;
      return route.abort();
    });

    await page.evaluate(async () => {
      const tools = await document.modelContext.getTools();
      const tool = tools.find((item) => item.name === "handwriting_generate");
      window.__generatePromise = document.modelContext
        .executeTool(tool, { text: "字" })
        .then((raw) => JSON.parse(raw));
    });

    // 冷却期间换成第二张图；这张图的解码被挂住，提交前的等待才会真正发生
    await page.getByTestId("background-image-input").setInputFiles({
      name: "bg-b.png",
      mimeType: "image/png",
      buffer,
    });
    const cancelB = page.getByRole("button", { name: "取消" });
    await expect(cancelB).toBeVisible();
    await cancelB.click();
    await page.waitForFunction(() => typeof window.__resolveBgDecode === "function");

    // 冷却结束后、背景图解码等待期间改坏字号/行距，再放行解码
    await page.waitForTimeout(3500);
    await page.getByTestId("font-size-input").fill("300");
    await page.getByTestId("line-spacing-input").fill("100");
    await page.evaluate(() => window.__resolveBgDecode());

    const result = await page.evaluate(() => window.__generatePromise);
    expect(result.status).toBe("error");
    expect(result.error_code).toBe("invalid_argument");
    expect(requested).toBe(false);
  });

  test("背景图尺寸读取失败时拒绝生成", async ({ page }) => {
    await page.addInitScript(() => {
      window.createImageBitmap = async () => {
        throw new Error("decode failed");
      };
    });
    await openHome(page);
    await waitForTools(page);
    await page.getByTestId("clear-dimensions-btn").click();
    await page.getByTestId("background-image-input").setInputFiles(SAMPLE_PAGE);
    const cancel = page.getByRole("button", { name: "取消" });
    await expect(cancel).toBeVisible();
    await cancel.click();

    const result = await callTool(page, "handwriting_generate", { text: "字" });
    expect(result.status).toBe("error");
    expect(result.error_code).toBe("background_image_unreadable");
  });

  test("页面宽高都清空时，WebMCP 生成按文字内容自动裁切", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);
    await setNumber(page, "font-size-input", 40);
    await setNumber(page, "line-spacing-input", 60);
    await setNumber(page, "margin-top-input", 20);
    await setNumber(page, "margin-bottom-input", 20);
    await setNumber(page, "margin-left-input", 20);
    await setNumber(page, "margin-right-input", 20);
    await page.getByTestId("clear-dimensions-btn").click();

    const result = await callTool(page, "handwriting_generate", { text: "自动裁切" });
    expect(result.status).toBe("success");
    // 一行文字的高度 = 60 + 20 + 20，宽度用后端默认页宽
    expect(result.source_width).toBe(2481);
    expect(result.source_height).toBe(100);
  });

  test("页面只填高度且放不下一行时，set_settings 拒绝", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);
    await page.getByTestId("clear-dimensions-btn").click();

    // 宽度留空不影响这条校验：高度本身必须容得下一行
    const result = await callTool(page, "handwriting_set_settings", {
      height: 100,
      line_spacing: 200,
      margin_top: 50,
      margin_bottom: 50,
    });
    expect(result.status).toBe("error");
    expect(result.error_code).toBe("invalid_argument");
  });

  test("页面只填宽度时，工具仍可改设置并生成（高度按文字内容算）", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);
    await page.getByTestId("height-input").fill("");
    await setNumber(page, "width-input", 400);
    await setNumber(page, "font-size-input", 40);
    await setNumber(page, "line-spacing-input", 60);
    await setNumber(page, "margin-top-input", 20);
    await setNumber(page, "margin-bottom-input", 20);
    await setNumber(page, "margin-left-input", 20);
    await setNumber(page, "margin-right-input", 20);

    // 宽高只填一项是合法状态，set_settings 不能因为“没成对”被拒
    const updated = await callTool(page, "handwriting_set_settings", {
      underlined: false,
    });
    expect(updated.status).toBe("success");
    expect(updated.settings.width).toBe(400);
    expect(updated.settings.height).toBeNull();

    const result = await callTool(page, "handwriting_generate", { text: "自动裁切" });
    expect(result.status).toBe("success");
    expect(result.source_width).toBe(400);
    // 一行字：行距 60 + 上下边距 20 + 20
    expect(result.source_height).toBe(100);
  });

  test("冷却期间把宽度改成非法值会在提交前被拦截", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);
    await establishCooldown(page);

    await page.evaluate(async () => {
      const tools = await document.modelContext.getTools();
      const tool = tools.find((item) => item.name === "handwriting_generate");
      window.__secondPromise = document.modelContext
        .executeTool(tool, { text: "第二次" })
        .then((raw) => JSON.parse(raw));
    });
    await page.getByTestId("width-input").fill("-1");
    const result = await page.evaluate(() => window.__secondPromise);

    expect(result.status).toBe("error");
    expect(result.error_code).toBe("invalid_argument");
  });

  test("切换内置字体后仍能重新选中上传的字体并生成", async ({ page }) => {
    await openHome(page);
    await waitForTools(page);

    await page.getByTestId("font-file-input").setInputFiles({
      name: "uploaded-test.ttf",
      mimeType: "font/ttf",
      buffer: fs.readFileSync(SAMPLE_FONT),
    });
    await expect(
      page.getByTestId("font-select").locator("option", { hasText: "uploaded-test.ttf" })
    ).toHaveCount(1);

    // 先切内置字体：applyPresetFont 会清掉当前 fontFile
    const switched = await callTool(page, "handwriting_set_settings", {
      font: "华阳手写体.ttf",
    });
    expect(switched.status).toBe("success");

    // 再切回上传字体：实现必须从 uploadedFontFiles 恢复 File，否则请求只有 font_option
    const restored = await callTool(page, "handwriting_set_settings", {
      font: "uploaded-test.ttf",
    });
    expect(restored.status).toBe("success");

    const result = await callTool(page, "handwriting_generate", {
      text: "字体",
      width: 400,
      height: 300,
      font_size: 40,
      line_spacing: 60,
      margin_top: 20,
      margin_bottom: 20,
      margin_left: 20,
      margin_right: 20,
    });
    expect(result.status).toBe("success");
    expect(result.font).toBe("uploaded-test.ttf");
  });
});

