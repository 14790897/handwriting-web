// WebMCP：把本站的手写生成能力注册成浏览器内 AI 代理可调用的工具。
//
// 规范早期把入口放在 navigator.modelContext，2026 年 5 月起迁到 document.modelContext，
// 并移除了 provideContext / unregisterTool；这里优先用新入口，同时兼容旧入口和旧 polyfill。
// 注册失败不能影响页面本身，所以所有异常都在这里吞掉并只打日志。
//
// 版本差异：Chrome 149 起进入 origin trial（本地测试可开 chrome://flags/#enable-webmcp-testing）；
// Chrome 153 起 execute 才会收到 { signal }，更早版本调用方的取消无法中断工具内部流程。
// 旧版 navigator.modelContext 用 unregisterTool(name) 注销，注册时传的 signal 可能被忽略。
//
// 参考：https://developer.chrome.com/docs/ai/webmcp/imperative-api
//      https://webmachinelearning.github.io/webmcp/

const DEFAULT_IMAGE_MAX_WIDTH = 800;
const MAX_IMAGE_MAX_WIDTH = 1600;
const JPEG_QUALITY = 0.85;

export class WebMcpError extends Error {
  constructor(code, message) {
    super(message);
    this.name = "WebMcpError";
    this.code = code;
  }
}

function getModelContext() {
  if (typeof document === "undefined") return null;
  if (document.modelContext) return document.modelContext;
  if (typeof navigator !== "undefined" && navigator.modelContext) {
    return navigator.modelContext;
  }
  return null;
}

// 工具内部抛错时，规范只会把 OperationError 这个名字传回给代理（防止泄漏实现细节），
// 具体错误信息代理看不到。所以失败也走正常返回值，让代理能读到原因并自行纠正。
async function runTool(handler) {
  try {
    return await handler();
  } catch (error) {
    if (error && error.name === "AbortError") {
      return { status: "error", error_code: "cancelled", message: "操作已取消。Cancelled." };
    }
    const code = error && error.code ? error.code : "internal_error";
    const message = error && error.message ? error.message : String(error);
    return { status: "error", error_code: code, message };
  }
}

function readImageMaxWidth(value) {
  if (value === undefined || value === null) return DEFAULT_IMAGE_MAX_WIDTH;
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return DEFAULT_IMAGE_MAX_WIDTH;
  return Math.min(MAX_IMAGE_MAX_WIDTH, Math.max(200, Math.round(parsed)));
}

function blobToDataUrl(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("读取生成图片失败"));
    reader.readAsDataURL(blob);
  });
}

function loadImage(url) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("无法解码生成的图片"));
    image.src = url;
  });
}

// 把后端返回的整页 PNG 缩成代理能接受的大小；不缩放时保留原始 PNG，避免有损压缩破坏笔迹。
async function blobToToolImage(blob, maxWidth, keepAlpha) {
  const objectUrl = URL.createObjectURL(blob);
  try {
    const image = await loadImage(objectUrl);
    const naturalWidth = image.naturalWidth || image.width;
    const naturalHeight = image.naturalHeight || image.height;
    if (!naturalWidth || !naturalHeight) {
      throw new Error("生成的图片尺寸无效");
    }

    if (naturalWidth <= maxWidth) {
      const dataUrl = await blobToDataUrl(blob);
      return {
        dataUrl,
        mimeType: blob.type || "image/png",
        width: naturalWidth,
        height: naturalHeight,
        sourceWidth: naturalWidth,
        sourceHeight: naturalHeight,
        resized: false,
      };
    }

    const scale = maxWidth / naturalWidth;
    const width = Math.max(1, Math.round(naturalWidth * scale));
    const height = Math.max(1, Math.round(naturalHeight * scale));
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("浏览器不支持 Canvas，无法缩放生成的图片");
    const mimeType = keepAlpha ? "image/png" : "image/jpeg";
    if (mimeType === "image/jpeg") {
      // JPEG 没有 alpha 通道，透明区域会变黑，先铺白底
      context.fillStyle = "#ffffff";
      context.fillRect(0, 0, width, height);
    }
    context.imageSmoothingEnabled = true;
    context.imageSmoothingQuality = "high";
    context.drawImage(image, 0, 0, width, height);

    return {
      dataUrl: canvas.toDataURL(mimeType, JPEG_QUALITY),
      mimeType,
      width,
      height,
      sourceWidth: naturalWidth,
      sourceHeight: naturalHeight,
      resized: true,
    };
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

const SETTING_DESCRIPTIONS = {
  font: "字体文件名，取值必须来自 handwriting_list_fonts 返回的 fonts；省略则沿用页面当前字体。Font file name from handwriting_list_fonts.",
  font_size: "字号（像素），默认沿用页面当前值。Font size in pixels.",
  line_spacing: "行距（像素），必须不小于字号。Line spacing in pixels; must be >= font_size.",
  width: "页面宽度（像素），需与 height 同时提供。Page width in pixels; provide together with height.",
  height: "页面高度（像素），需与 width 同时提供。Page height in pixels; provide together with width.",
  margin_top: "上边距（像素）。Top margin in pixels.",
  margin_bottom: "下边距（像素）。Bottom margin in pixels.",
  margin_left: "左边距（像素）。Left margin in pixels.",
  margin_right: "右边距（像素）。Right margin in pixels.",
  underlined: "是否绘制笔记本横线。Whether to draw ruled notebook lines.",
  english_spacing: "英文单词之间是否加宽间距。Whether to widen spacing between English words.",
  transparent_background: "是否导出透明背景（只保留笔画）。Whether to keep a transparent background (strokes only).",
};

const INTEGER_SETTING_LIMITS = {
  font_size: [10, 400],
  line_spacing: [10, 2000],
  width: [100, 20000],
  height: [100, 20000],
  margin_top: [0, 5000],
  margin_bottom: [0, 5000],
  margin_left: [0, 5000],
  margin_right: [0, 5000],
};

function buildSettingProperties() {
  const properties = {};
  Object.entries(INTEGER_SETTING_LIMITS).forEach(([name, [minimum, maximum]]) => {
    properties[name] = {
      type: "integer",
      minimum,
      maximum,
      description: SETTING_DESCRIPTIONS[name],
    };
  });
  properties.font = { type: "string", description: SETTING_DESCRIPTIONS.font };
  ["underlined", "english_spacing", "transparent_background"].forEach((name) => {
    properties[name] = { type: "boolean", description: SETTING_DESCRIPTIONS[name] };
  });
  return properties;
}

function buildToolDefinitions(host) {
  const settingProperties = buildSettingProperties();

  return [
    {
      name: "handwriting_list_fonts",
      title: "列出手写字体 / List handwriting fonts",
      description:
        "列出本站当前可用的手写字体名称，供 handwriting_generate 的 font 参数使用。" +
        " List the handwriting fonts available on this site. Pass one of the returned names as the `font` argument of handwriting_generate.",
      inputSchema: {
        type: "object",
        properties: {},
        additionalProperties: false,
      },
      annotations: { readOnlyHint: true },
      execute: () =>
        runTool(async () => {
          const result = await host.listFonts();
          return { status: "success", ...result };
        }),
    },
    {
      name: "handwriting_get_settings",
      title: "读出手写设置 / Get handwriting settings",
      description:
        "读取页面当前的手写参数（字体、字号、行距、页面尺寸、边距、是否画横线等）。" +
        " Read the current handwriting settings shown on the page.",
      inputSchema: {
        type: "object",
        properties: {},
        additionalProperties: false,
      },
      annotations: { readOnlyHint: true },
      execute: () =>
        runTool(async () => {
          const result = await host.getSettings();
          return { status: "success", ...result };
        }),
    },
    {
      name: "handwriting_set_settings",
      title: "修改手写设置 / Update handwriting settings",
      description:
        "修改页面上的手写参数。只传需要改的字段，未传的保持原样；修改会同步显示在页面控件上。" +
        " Update the handwriting settings on the page. Only pass the fields to change; omitted fields keep their current values.",
      inputSchema: {
        type: "object",
        properties: settingProperties,
        additionalProperties: false,
      },
      execute: (input) =>
        runTool(async () => {
          const result = await host.applySettings(input && typeof input === "object" ? input : {});
          return { status: "success", ...result };
        }),
    },
    {
      name: "handwriting_generate",
      title: "生成手写预览 / Generate handwriting preview",
      description:
        "根据文字生成手写图片，并把结果显示在页面预览区。text 支持中文、英文与换行；可选地同时覆盖字体和排版参数。" +
        " 返回第一页的图片（Data URL）及尺寸信息；完整多页导出或 PDF 请让用户在页面上点击对应按钮。" +
        " Generate a handwritten image from text and show it in the page preview. Accepts Chinese, English and line breaks." +
        " Returns the first page as a data URL; for all pages or PDF, ask the user to use the page buttons.",
      inputSchema: {
        type: "object",
        properties: {
          text: {
            type: "string",
            minLength: 1,
            maxLength: 10000,
            description: "要生成的手写文字，支持中英文和换行。Text to render as handwriting.",
          },
          ...settingProperties,
          include_image: {
            type: "boolean",
            description:
              "是否在返回值里附带图片 Data URL，默认 true。Whether to include the image data URL in the result (default true).",
          },
          image_max_width: {
            type: "integer",
            minimum: 200,
            maximum: MAX_IMAGE_MAX_WIDTH,
            description:
              "返回图片的最大宽度（像素），默认 800。超过该宽度的图片会等比缩小。Max width of the returned image in pixels (default 800).",
          },
        },
        required: ["text"],
        additionalProperties: false,
      },
      execute: (input, options) =>
        runTool(async () => {
          const args = input && typeof input === "object" ? input : {};
          const signal = options && options.signal ? options.signal : undefined;
          const generated = await host.generate(args, signal);
          const payload = {
            status: "success",
            task_id: generated.taskId,
            font: generated.font,
            settings: generated.settings,
            preview_only: true,
            pages_returned: 1,
            note: "预览模式只返回第一页；需要全部页面或 PDF 时，请让用户点击页面上的生成按钮。Preview mode returns only the first page; ask the user to click the page buttons for all pages or PDF.",
          };
          if (args.include_image !== false) {
            const maxWidth = readImageMaxWidth(args.image_max_width);
            const keepAlpha = Boolean(generated.settings && generated.settings.transparent_background);
            const image = await blobToToolImage(generated.blob, maxWidth, keepAlpha);
            payload.image_data_url = image.dataUrl;
            payload.image_mime_type = image.mimeType;
            payload.image_width = image.width;
            payload.image_height = image.height;
            payload.source_width = image.sourceWidth;
            payload.source_height = image.sourceHeight;
            payload.image_resized = image.resized;
          }
          return payload;
        }),
    },
  ];
}

/**
 * 同步创建注册任务，让调用方在注册完成前就能拿到 dispose。
 * HomeView 在 mounted() 里创建、beforeUnmount() 里 dispose，避免异步注册
 * 在视图销毁后才完成、把工具绑到旧视图上。
 */
export function createHandwritingWebMcpRegistration(host, controller = new AbortController()) {
  let cleanup = null;
  const ready = registerHandwritingWebMcpTools(host, controller).then((fn) => {
    cleanup = fn;
    // dispose 先于注册完成：立即清理，兼容忽略 signal 的旧宿主
    if (controller.signal.aborted && typeof cleanup === "function") {
      cleanup();
      cleanup = null;
    }
    return fn;
  });
  return {
    ready,
    dispose() {
      controller.abort();
      if (typeof cleanup === "function") {
        cleanup();
        cleanup = null;
      }
    },
  };
}

/**
 * 注册 WebMCP 工具。不支持时返回 null；成功时返回清理函数。
 *
 * host 需要提供：
 *   listFonts() -> { count, selected, fonts }
 *   getSettings() -> { settings, page_limit }
 *   applySettings(input) -> { settings }
 *   generate(input, signal) -> { taskId, blob, font, settings }
 */
export async function registerHandwritingWebMcpTools(host, controller = new AbortController()) {
  const modelContext = getModelContext();
  if (!modelContext) return null;
  const signal = controller.signal;
  const tools = buildToolDefinitions(host);

  if (typeof modelContext.registerTool === "function") {
    const registeredNames = [];
    for (const tool of tools) {
      if (signal.aborted) break;
      try {
        await modelContext.registerTool(tool, { signal });
        registeredNames.push(tool.name);
      } catch (error) {
        if (signal.aborted) break;
        console.warn(`[WebMCP] 注册工具 ${tool.name} 失败:`, error);
      }
    }
    if (registeredNames.length === 0) return null;
    console.info(`[WebMCP] 已注册 ${registeredNames.length} 个手写工具`);
    return () => {
      // 旧版 navigator.modelContext 用 unregisterTool(name)，且可能忽略注册时传的 signal
      if (typeof modelContext.unregisterTool === "function") {
        for (const name of registeredNames) {
          try {
            modelContext.unregisterTool(name);
          } catch (error) {
            console.warn(`[WebMCP] 注销工具 ${name} 失败:`, error);
          }
        }
      }
      controller.abort();
    };
  }

  // 旧版 polyfill 只实现了批量 provideContext
  if (typeof modelContext.provideContext === "function" && !signal.aborted) {
    try {
      await modelContext.provideContext({ tools });
      if (signal.aborted) {
        if (typeof modelContext.clearContext === "function") modelContext.clearContext();
        return null;
      }
      console.info(`[WebMCP] 已通过 provideContext 注册 ${tools.length} 个手写工具`);
      return () => {
        if (typeof modelContext.clearContext === "function") {
          modelContext.clearContext();
        }
        controller.abort();
      };
    } catch (error) {
      if (!signal.aborted) {
        console.warn("[WebMCP] provideContext 注册失败:", error);
      }
    }
  }

  return null;
}
