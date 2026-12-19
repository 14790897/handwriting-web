const fs = require("fs");
const { test, expect, openHome, fillText, setNumber, useSmallCanvas, expectPreviewImageLoaded } = require("./fixtures");

test.describe("手写生成主流程（真实后端渲染）", () => {
  test("预览：输入文字后返回真实手写图片", async ({ page }) => {
    await openHome(page);
    await useSmallCanvas(page);
    await fillText(page, "你好世界");

    await page.getByTestId("preview-btn").click();

    await expectPreviewImageLoaded(page);
  });

  test("生成完整手写图片：下载 zip 且内容是真实压缩包", async ({ page }) => {
    await openHome(page);
    await useSmallCanvas(page);
    await fillText(page, "测试");

    const downloadPromise = page.waitForEvent("download", { timeout: 120_000 });
    await page.getByTestId("generate-image-btn").click();
    const download = await downloadPromise;

    expect(download.suggestedFilename()).toBe("images.zip");
    const buffer = fs.readFileSync(await download.path());
    expect(buffer.subarray(0, 2).toString("latin1")).toBe("PK");
    expect(buffer.length).toBeGreaterThan(1000);

    // 网页版的落盘位置是浏览器说了算，页面拿不到绝对路径，但必须说清去哪儿找；
    // 路径提示块只属于桌面版，这里不该出现（用户反馈「不知道文件在哪里」）
    await expect(page.getByTestId("message-info")).toContainText("浏览器的「下载」文件夹");
    await expect(page.getByTestId("download-saved-hint")).toHaveCount(0);
  });

  test("生成 PDF：下载的是 PDF 本身，且体积落在导出预算内", async ({ page }) => {
    await openHome(page);
    await useSmallCanvas(page, { fontSize: 32, lineSpacing: 45 });
    // 24 个字在 400x300 画布上固定在单页内，体积才可比
    await fillText(page, "静夜思床前明月光疑是地上霜举头望明月低头思故乡春眠不觉晓");

    const downloadPromise = page.waitForEvent("download", { timeout: 120_000 });
    await page.getByTestId("generate-pdf-btn").click();
    const download = await downloadPromise;

    // 用户拿到的必须能直接打开：不是包着 PDF 的 zip
    expect(download.suggestedFilename()).toBe("images.pdf");
    const buffer = fs.readFileSync(await download.path());
    expect(buffer.subarray(0, 5).toString("latin1")).toBe("%PDF-");

    // PDF 体积决定下载耗时：同一页按质量 95 导出约 27 KB，回到高质就会顶破这条线。
    // 手写渲染本身带随机扰动，同样的输入压出来会有几百字节的抖动（CI 实测 19.9-20.4 KB），
    // 贴着 20 KB 卡会随机翻车，所以留出余量 —— 但仍要远低于 27 KB 才算没回归。
    expect(buffer.length).toBeLessThan(24_000);
    expect(buffer.length).toBeGreaterThan(1000);

    // 前端收到的字节数要和落盘大小一致，顺带确认走的是 pdf 分支
    await expect(page.getByTestId("pdf-download-bytes")).toHaveText(String(buffer.length));
  });

  test("字号大于行距时前端直接拦截，不会发出请求", async ({ page }) => {
    await openHome(page);
    await fillText(page, "测试");
    await setNumber(page, "font-size-input", 200);
    await setNumber(page, "line-spacing-input", 100);

    let requested = false;
    await page.route("**/api/generate_handwriting", (route) => {
      requested = true;
      return route.abort();
    });

    await page.getByTestId("preview-btn").click();

    await expect(page.getByText("字体大小不能大于行间距")).toBeVisible();
    expect(requested).toBe(false);
  });

  test("宽高留空且没有背景图时，页面按文字内容自动裁切", async ({ page }) => {
    await openHome(page);
    await useSmallCanvas(page, { fontSize: 50, lineSpacing: 60 });
    await page.getByTestId("clear-dimensions-btn").click();
    await expect(page.getByTestId("auto-page-size-hint")).toBeVisible();
    await fillText(page, "自动裁切");

    await page.getByTestId("preview-btn").click();

    await expectPreviewImageLoaded(page);
    const size = await page.getByTestId("preview-image").evaluate((el) => ({
      width: el.naturalWidth,
      height: el.naturalHeight,
    }));
    // 一行字：行距 60 + 上下边距 20 + 20；宽度用后端默认页宽
    expect(size).toEqual({ width: 2481, height: 100 });
  });

  test("只填宽度、高度留空时不再被前端拦截，高度按文字内容算", async ({ page }) => {
    await openHome(page);
    await useSmallCanvas(page, { fontSize: 50, lineSpacing: 60 });
    // 清空高度、保留宽度：以前空串会被当成 0，撞上“边距和不能大于高度”的校验
    await page.getByTestId("height-input").fill("");
    await fillText(page, "自动裁切");

    await page.getByTestId("preview-btn").click();

    await expectPreviewImageLoaded(page);
    const size = await page.getByTestId("preview-image").evaluate((el) => ({
      width: el.naturalWidth,
      height: el.naturalHeight,
    }));
    expect(size).toEqual({ width: 400, height: 100 });
  });
});
