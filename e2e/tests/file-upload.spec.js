const path = require("path");
const { test, expect, openHome } = require("./fixtures");

test.describe("文本文件上传", () => {
  test("上传 txt 后自动填充正文并显示文件名", async ({ page }) => {
    await openHome(page);

    await page
      .getByTestId("text-file-input")
      .setInputFiles(path.join(__dirname, "..", "fixtures", "sample-letter.txt"));

    await expect(page.getByTestId("text-input")).toHaveValue(/这是一份用于端到端测试的文本文件。/);
    await expect(page.getByTestId("text-file-name")).toHaveText("sample-letter.txt");
  });

  test("上传带表格的 docx 时表格里的文字也会被读出来", async ({ page }) => {
    await openHome(page);

    await page
      .getByTestId("text-file-input")
      .setInputFiles(path.join(__dirname, "..", "fixtures", "sample-table.docx"));

    await expect(page.getByTestId("text-input")).toHaveValue(
      "表格前正文\n姓名 年龄\n张三 三十\n表格后正文"
    );
    await expect(page.getByTestId("text-file-name")).toHaveText("sample-table.docx");
  });

  test("上传文本框里的表格 docx 时文字也能读出来且不重复", async ({ page }) => {
    await openHome(page);

    await page
      .getByTestId("text-file-input")
      .setInputFiles(path.join(__dirname, "..", "fixtures", "sample-textbox-table.docx"));

    await expect(page.getByTestId("text-input")).toHaveValue(
      "表格前正文\n姓名 年龄\n张三 三十\n表格后正文"
    );
    await expect(page.getByTestId("text-file-name")).toHaveText("sample-textbox-table.docx");
  });

  test("上传被拒绝时不显示失败文件名，保留旧正文与撤销状态", async ({ page }) => {
    await openHome(page);

    await page
      .getByTestId("text-file-input")
      .setInputFiles(path.join(__dirname, "..", "fixtures", "sample-letter.txt"));
    await expect(page.getByTestId("text-input")).toHaveValue(/这是一份用于端到端测试的文本文件。/);
    await expect(page.getByTestId("text-file-name")).toHaveText("sample-letter.txt");

    await page.getByTestId("letter-format-btn").click();
    await expect(page.getByTestId("letter-dialog")).toBeVisible();
    await page.getByTestId("letter-signature-input").fill("小明");
    await page.getByTestId("letter-date-input").fill("2026年12月18日");
    await page.getByTestId("letter-apply-btn").click();
    await expect(page.getByTestId("letter-dialog")).toBeHidden();
    const formatted = await page.getByTestId("text-input").inputValue();
    await expect(page.getByTestId("letter-undo-btn")).toBeVisible();

    await page.route("**/api/textfileprocess", (route) =>
      route.fulfill({
        status: 413,
        contentType: "application/json",
        body: JSON.stringify({ error: "DOCX content is too large to process" }),
      })
    );
    const rejected = page.waitForResponse("**/api/textfileprocess");
    await page
      .getByTestId("text-file-input")
      .setInputFiles(path.join(__dirname, "..", "fixtures", "sample-table.docx"));
    expect((await rejected).status()).toBe(413);

    await expect(page.getByTestId("text-upload-error")).toBeVisible();
    await expect(page.getByTestId("text-upload-error")).toContainText(
      /上传失败：文档内容过大或结构过于复杂/
    );
    await expect(page.getByTestId("text-input")).toHaveValue(formatted);
    await expect(page.getByTestId("text-file-name")).toHaveText("sample-letter.txt");
    await expect(page.getByTestId("text-file-input")).toHaveValue("");
    await expect(page.getByTestId("letter-undo-btn")).toBeVisible();
    expect(
      await page.evaluate(() => localStorage.getItem("selectedTextFileName"))
    ).toBe(JSON.stringify("sample-letter.txt"));
  });

  test("上传嵌套过深时提示对应原因并保留原正文", async ({ page }) => {
    await openHome(page);
    await page.getByTestId("text-input").fill("原有正文");

    await page.route("**/api/textfileprocess", (route) =>
      route.fulfill({
        status: 400,
        contentType: "application/json",
        body: JSON.stringify({ error: "DOCX HTML nesting is too deep to process" }),
      })
    );
    const rejected = page.waitForResponse("**/api/textfileprocess");
    await page
      .getByTestId("text-file-input")
      .setInputFiles(path.join(__dirname, "..", "fixtures", "sample-table.docx"));
    expect((await rejected).status()).toBe(400);

    await expect(page.getByTestId("text-upload-error")).toContainText(
      /上传失败：文档嵌套层级过深/
    );
    await expect(page.getByTestId("text-input")).toHaveValue("原有正文");
    await expect(page.getByTestId("text-file-name")).toHaveCount(0);
    await expect(page.getByTestId("text-file-input")).toHaveValue("");
  });

  test("较早的上传晚到不会覆盖较新的上传结果", async ({ page }) => {
    await openHome(page);

    let markFirstStarted;
    const firstStarted = new Promise((resolve) => {
      markFirstStarted = resolve;
    });
    let releaseFirst;
    const firstGate = new Promise((resolve) => {
      releaseFirst = resolve;
    });
    let count = 0;
    await page.route("**/api/textfileprocess", async (route) => {
      count += 1;
      if (count === 1) {
        markFirstStarted();
        await firstGate;
      }
      await route.continue();
    });
    await page
      .getByTestId("text-file-input")
      .setInputFiles(path.join(__dirname, "..", "fixtures", "sample-table.docx"));
    await firstStarted;
    await page
      .getByTestId("text-file-input")
      .setInputFiles(path.join(__dirname, "..", "fixtures", "sample-letter.txt"));
    await expect(page.getByTestId("text-input")).toHaveValue(
      /这是一份用于端到端测试的文本文件。/
    );
    await expect(page.getByTestId("text-file-name")).toHaveText("sample-letter.txt");

    const lateResponse = page.waitForResponse("**/api/textfileprocess");
    releaseFirst();
    expect((await lateResponse).status()).toBe(200);
    await page.waitForTimeout(200);

    await expect(page.getByTestId("text-input")).toHaveValue(
      /这是一份用于端到端测试的文本文件。/
    );
    await expect(page.getByTestId("text-file-name")).toHaveText("sample-letter.txt");
  });

  test("本地存储写满时上传结果仍会显示在输入框", async ({ page }) => {
    await page.addInitScript(() => {
      const originalSetItem = Storage.prototype.setItem;
      Storage.prototype.setItem = function (key, value) {
        if (key === "text") {
          throw new DOMException("Quota exceeded", "QuotaExceededError");
        }
        return originalSetItem.call(this, key, value);
      };
    });
    await openHome(page);

    await page
      .getByTestId("text-file-input")
      .setInputFiles(path.join(__dirname, "..", "fixtures", "sample-letter.txt"));

    await expect(page.getByTestId("text-input")).toHaveValue(
      /这是一份用于端到端测试的文本文件。/
    );
    await expect(page.getByTestId("text-file-name")).toHaveText("sample-letter.txt");
    expect(await page.evaluate(() => localStorage.getItem("text"))).toBeNull();
  });

  test("上传途中切换布局会一起应用新文件名、新正文并清空撤销", async ({ page }) => {
    await openHome(page);
    await page.getByTestId("text-input").fill("亲爱的妈妈：\n\n最近一切都好。");
    await page.getByTestId("letter-format-btn").click();
    await expect(page.getByTestId("letter-dialog")).toBeVisible();
    await page.getByTestId("letter-signature-input").fill("小明");
    await page.getByTestId("letter-date-input").fill("2026年12月18日");
    await page.getByTestId("letter-apply-btn").click();
    await expect(page.getByTestId("letter-dialog")).toBeHidden();
    await expect(page.getByTestId("letter-undo-btn")).toBeVisible();

    let markStarted;
    const uploadStarted = new Promise((resolve) => {
      markStarted = resolve;
    });
    let releaseUpload;
    const uploadGate = new Promise((resolve) => {
      releaseUpload = resolve;
    });
    await page.route("**/api/textfileprocess", async (route) => {
      markStarted();
      await uploadGate;
      await route.continue();
    });
    const responsePromise = page.waitForResponse("**/api/textfileprocess");
    await page
      .getByTestId("text-file-input")
      .setInputFiles(path.join(__dirname, "..", "fixtures", "sample-table.docx"));
    await uploadStarted;
    await page.getByTestId("layout-toggle-btn").click();
    await expect(page.getByTestId("legacy-layout")).toBeVisible();
    releaseUpload();
    expect((await responsePromise).status()).toBe(200);

    await expect(page.getByTestId("text-input")).toHaveValue(
      "表格前正文\n姓名 年龄\n张三 三十\n表格后正文"
    );
    await expect(page.getByTestId("text-file-name")).toHaveText("sample-table.docx");
    await expect(page.getByTestId("letter-undo-btn")).toHaveCount(0);
  });
});
