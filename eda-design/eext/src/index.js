"use strict";
/**
 * eda-design 面板扩展入口（宿主加载约定：edaEsbuildExportName.<registerFn>）。
 *
 * 边界（ADR-001 / ADR-020）：
 * - 这里只读取本机服务 /health 并打开一个 iframe，**不写画布、不调 eda.sch/pcb 写接口**；
 * - 面板的数值全部由服务端计算，扩展只做「门禁 + 打开」；
 * - 版本不一致就拒绝打开：扩展与服务必须同版，谁落后就明确告诉用户去更新哪一边。
 *
 * 构建时版本号由 `./bin/eda-design eext` 注入。
 */
var edaEsbuildExportName = (function () {
  "use strict";

  var VERSION = "{{VERSION}}";
  var HOST = "127.0.0.1";
  var PORT = 8765;
  var WINDOW_ID = "eda-design-panel";
  var PROBE_TIMEOUT_MS = 2500;
  var PANEL_WIDTH = 1180;
  var PANEL_HEIGHT = 760;

  function baseUrl() {
    return "http://" + HOST + ":" + PORT;
  }

  function panelUrl() {
    return baseUrl() + "/panel/";
  }

  function healthUrl() {
    return baseUrl() + "/health";
  }

  function describeError(err) {
    if (!err) return "未知错误";
    if (typeof err === "string") return err;
    return err.message ? String(err.message) : String(err);
  }

  function versionParts(value) {
    var text = String(value == null ? "" : value).trim().toLowerCase();
    if (text.charAt(0) === "v") text = text.slice(1);
    text = text.split("+")[0].split("-")[0];
    return text.split(".").map(function (part) {
      var n = parseInt(part, 10);
      return isNaN(n) ? 0 : n;
    });
  }

  /** 语义化版本比较：a>b 返回 1，a<b 返回 -1，相等返回 0。 */
  function compareVersions(a, b) {
    var left = versionParts(a);
    var right = versionParts(b);
    var len = Math.max(left.length, right.length);
    for (var i = 0; i < len; i += 1) {
      var diff = (left[i] || 0) - (right[i] || 0);
      if (diff !== 0) return diff > 0 ? 1 : -1;
    }
    return 0;
  }

  /** 纯函数：/health 内容 vs 扩展版本。测试直接调用这一层。 */
  function judgeHealth(health, extVersion) {
    if (!health || typeof health !== "object" || health.service !== "eda-design") {
      return {
        ok: false,
        code: "not-eda-design",
        detail: "端口上的服务不是 eda-design（/health 里没有 service=eda-design）"
      };
    }
    if (health.version !== extVersion) {
      return {
        ok: false,
        code: "version-mismatch",
        serviceVersion: health.version || "(未知)",
        extensionVersion: extVersion,
        detail: "扩展 " + extVersion + " / 服务 " + (health.version || "(未知)")
      };
    }
    return { ok: true, serviceVersion: health.version };
  }

  /** 读 /health。超时不挂死：2.5s 后按失败返回。 */
  function probe() {
    return new Promise(function (resolve) {
      var settled = false;
      var timer = setTimeout(function () {
        settle({ ok: false, code: "timeout", detail: "2.5 秒内没有响应" });
      }, PROBE_TIMEOUT_MS);

      function settle(value) {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(value);
      }

      if (!eda || !eda.sys_ClientUrl || typeof eda.sys_ClientUrl.request !== "function") {
        settle({
          ok: false,
          code: "no-api",
          detail: "宿主没有 eda.sys_ClientUrl（需要 EasyEDA Pro 4.x 且扩展已启用）"
        });
        return;
      }

      var request;
      try {
        request = eda.sys_ClientUrl.request(healthUrl(), "GET");
      } catch (err) {
        settle({ ok: false, code: "unreachable", detail: describeError(err) });
        return;
      }

      Promise.resolve(request).then(function (res) {
        if (!res || !res.ok) {
          settle({
            ok: false,
            code: "http-error",
            detail: "HTTP " + (res && res.status ? res.status : "?")
          });
          return;
        }
        return res.text().then(function (text) {
          var health = null;
          try {
            health = JSON.parse(text);
          } catch (err) {
            health = null;
          }
          if (!health) {
            settle({ ok: false, code: "bad-json", detail: "/health 返回的不是 JSON" });
            return;
          }
          settle({ ok: true, health: health });
        });
      }).catch(function (err) {
        settle({ ok: false, code: "unreachable", detail: describeError(err) });
      });
    });
  }

  function showInfo(content, title) {
    try {
      eda.sys_Dialog.showInformationMessage(content, title);
    } catch (err) {
      try {
        eda.sys_Message.showToastMessage(String(content), "error", 8);
      } catch (err2) {
        // 对话框和 toast 都不可用时不要吞掉控制台信息
        if (typeof console !== "undefined") console.error("[eda-design]", content);
      }
    }
  }

  function gateFailureText(result) {
    var head = "没有打开 eda-design 面板。\n\n";
    if (result.code === "version-mismatch") {
      var which = compareVersions(result.serviceVersion, result.extensionVersion) > 0
        ? "服务比扩展新：重新生成并导入扩展 → ./bin/eda-design eext"
        : "扩展比服务新：重启服务 → ./bin/eda-design serve --port " + PORT;
      return head +
        "版本不一致：" + result.detail + "\n\n" + which + "\n\n" +
        "两边的版本号必须一致（同一个版本号贯穿服务与扩展）；" +
        "重建扩展后需在扩展管理器里重新导入 .eext。";
    }
    if (result.code === "not-eda-design") {
      return head + result.detail + "\n\n" +
        "端口 " + PORT + " 可能被别的程序占用。换端口不在本版支持范围内（扩展固定用 " + PORT + "）。";
    }
    if (result.code === "no-api") {
      return head + result.detail;
    }
    var reason = result.code === "timeout" ? "请求超时（2.5s）" : "连不上 " + healthUrl() + "：" + result.detail;
    return head + reason + "\n\n" +
      "两个常见原因，按顺序排查：\n" +
      "1) 服务没起：在 eda-design 目录执行\n" +
      "   ./bin/eda-design serve --port " + PORT + "\n" +
      "2) 扩展没有联网权限：高级 → 扩展管理器 → 已安装 → eda-design 面板 → 配置\n" +
      "   勾选「允许外部交互」，然后重新点菜单。\n\n" +
      "服务就绪后可用 `./bin/eda-design panel` 核对地址。";
  }

  async function openPanel() {
    var probeResult = await probe();
    if (!probeResult.ok) {
      showInfo(gateFailureText(probeResult), "eda-design：面板未打开");
      return;
    }
    var gate = judgeHealth(probeResult.health, VERSION);
    if (!gate.ok) {
      showInfo(gateFailureText(gate), "eda-design：版本不一致");
      return;
    }

    if (!eda.sys_IFrame || typeof eda.sys_IFrame.openIFrame !== "function") {
      showInfo(
        "宿主没有 eda.sys_IFrame.openIFrame（需要 EasyEDA Pro 4.x，且扩展已启用）。",
        "eda-design：面板未打开"
      );
      return;
    }

    var existed = false;
    try {
      existed = await eda.sys_IFrame.isIFrameAlreadyExist(WINDOW_ID);
    } catch (err) {
      existed = false;
    }
    if (existed) {
      // 重新打开而不是只 show：保证看到的是与当前版本一致的新页面
      try {
        await eda.sys_IFrame.closeIFrame(WINDOW_ID);
      } catch (err) {
        // 关不掉就继续尝试打开，openIFrame 会给出结果
      }
    }

    var opened = false;
    try {
      opened = await eda.sys_IFrame.openIFrame(
        "/iframe/panel.html",
        PANEL_WIDTH,
        PANEL_HEIGHT,
        WINDOW_ID,
        {
          title: "eda-design 设计面板 v" + VERSION,
          maximizeButton: true,
          minimizeButton: true,
          grayscaleMask: false
        }
      );
    } catch (err) {
      showInfo(
        "打开面板窗口失败：" + describeError(err) + "\n\n" +
        "可能是扩展包内的 iframe/panel.html 没有被安装器索引到；\n" +
        "重新导入 .eext，或在浏览器里直接打开：" + panelUrl(),
        "eda-design：面板未打开"
      );
      return;
    }
    if (!opened) {
      showInfo(
        "面板窗口没有打开成功。\n\n服务地址：" + baseUrl() + "\n" +
        "可以直接在浏览器里打开：" + panelUrl(),
        "eda-design：面板未打开"
      );
    }
  }

  async function checkService() {
    var probeResult = await probe();
    if (!probeResult.ok) {
      showInfo(gateFailureText(probeResult), "eda-design：服务检查");
      return;
    }
    var gate = judgeHealth(probeResult.health, VERSION);
    var health = probeResult.health;
    var lines = [
      "服务地址：" + baseUrl(),
      "服务版本：" + (health.version || "(未知)"),
      "扩展版本：" + VERSION,
      "结论：" + (gate.ok ? "一致，可以打开面板" : "不一致：" + gate.detail),
      "",
      "面板地址：" + panelUrl(),
      "拓扑：" + (Array.isArray(health.topologies) ? health.topologies.join("、") : "(未报告)"),
      "",
      "写画布不经过这里：落图仍走 easyeda CLI（sch apply）。"
    ];
    showInfo(lines.join("\n"), "eda-design：服务检查");
  }

  function about() {
    var editorVersion = "";
    try {
      if (eda.sys_Environment && typeof eda.sys_Environment.getEditorCurrentVersion === "function") {
        editorVersion = eda.sys_Environment.getEditorCurrentVersion();
      }
    } catch (err) {
      editorVersion = "";
    }
    showInfo(
      "eda-design 面板 v" + VERSION + "\n" +
      (editorVersion ? "EasyEDA：" + editorVersion + "\n" : "") +
      "\n" +
      "把「指标 → 模型 → 元件值 → 仿真 → 落图 → 对账」的设计结果放进 EasyEDA 窗口里看：\n" +
      "余量榜、扫频曲线、候选料替换、每个数字的溯源。\n\n" +
      "只读展示：面板不写画布；写画布仍然只有 easyeda CLI 一个入口。\n" +
      "数值全部由本机 eda-design 服务计算（默认 http://" + HOST + ":" + PORT + "/panel/）。\n\n" +
      "服务未启动或版本不一致时，面板不会打开，并给出该更新哪一边。",
      "关于 eda-design 面板"
    );
  }

  return {
    openPanel: openPanel,
    checkService: checkService,
    about: about,
    // 下面几个用于构建期/单测校验，不挂在菜单上
    compareVersions: compareVersions,
    judgeHealth: judgeHealth,
    panelUrl: panelUrl,
    version: VERSION
  };
})();
