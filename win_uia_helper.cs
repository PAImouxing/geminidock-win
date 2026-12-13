using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using UIAutomationClient;

/// <summary>
/// GeminiDock-Win native UI Automation helper (zero focus-steal, zero mouse/keyboard/clipboard).
/// Uses CUIAutomation8 (IUIAutomation2) with AutoSetFocus = 0 so Chromium/Electron Gemini.exe
/// stays silently in background or Virtual Desktop 2 without activating or switching desktops.
///
/// Optimized single-process fast path:
///   - Adaptive 30-50ms readiness polling (eliminates fixed sleep overhead)
///   - Skips redundant "New chat" clicks when already on a clean blank Task page
///   - Single-process `dispatch-watch` eliminates repeated .NET CLR cold-starts during polling
///   - Extracts clean assistant reply after "Gemini 说" / "Gemini said"
///
/// Exit codes:
///  0  : success
///  2  : invalid arguments
///  11 : Gemini.exe window not found or minimized
///  12 : failed to confirm/switch to Task mode
///  14 : failed to locate input editor or submit prompt
///  16 : generation stopped before DONE appeared
///  18 : active generation/task in progress (stop button visible)
///  19 : waiting for human approval on confirmation card
///  20 : blocked by safety/auth/captcha/rate-limit state
///  124: timeout
/// </summary>
class GeminiUiaHelper
{
    private const int DWMWA_CLOAKED = 14;
    private const uint WM_NULL = 0x0000;
    private const int ERR_ARGS = 2;
    private const int ERR_NO_WINDOW = 11;
    private const int ERR_TASK_MODE = 12;
    private const int ERR_INPUT_SUBMIT = 14;
    private const int ERR_STALLED = 16;
    private const int ERR_BUSY = 18;
    private const int ERR_NEEDS_APPROVAL = 19;
    private const int ERR_SAFETY_BLOCK = 20;
    private const int ERR_TIMEOUT = 124;

    [DllImport("user32.dll")]
    private static extern bool IsIconic(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool PostMessage(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);

    [DllImport("dwmapi.dll")]
    private static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out int pvAttribute, int cbAttribute);

    private static readonly string[] TaskBtnNames = { "任务", "Task", "Tasks" };
    private static readonly string[] ChatBtnNames = { "对话", "Chat" };
    private static readonly string[] NewChatNames = { "发起新对话", "New chat", "发起新任务", "New task" };
    private static readonly string[] SendBtnNames = { "发送", "Send", "Submit", "提交" };
    private static readonly string[] StopBtnNames = { "停止", "停止回答", "停止生成", "Stop", "Stop response", "Stop generating" };
    private static readonly string[] TaskPlaceholders = { "描述任务", "Describe a task", "Describe your task" };
    private static readonly string[] BlankPlaceholders = { "描述任务", "Describe a task", "Describe your task", "问问 Gemini", "Ask Gemini" };
    private static readonly string[] ReplyMarkers = { "Gemini 说", "Gemini said" };
    private static readonly string[] ConfirmCardMarkers = {
        "要运行吗", "是否允许", "允许一次", "始终允许", "需要你的批准", "需要您的批准",
        "Do you want to run", "Allow once", "Always allow", "wants to run", "requires your approval", "Approve or deny"
    };
    private static readonly string[] ConfirmPositiveButtons = {
        "允许", "允许一次", "始终允许", "同意", "批准", "继续",
        "Allow", "Allow once", "Always allow", "Approve", "Run", "Continue"
    };
    private static readonly string[] ConfirmNegativeButtons = {
        "拒绝", "不允许", "取消",
        "Deny", "Decline", "Reject", "Cancel"
    };
    private static readonly string[] ConfirmAllowedButtons = {
        "允许", "允许一次", "始终允许", "同意", "批准", "继续", "拒绝", "不允许", "取消",
        "Allow", "Allow once", "Always allow", "Approve", "Run", "Continue", "Deny", "Decline", "Reject", "Cancel"
    };
    private static readonly string[] CaptchaMarkers = {
        "reCAPTCHA", "人机身份验证", "证明您不是机器人", "verify you are human", "I'm not a robot", "unusual traffic"
    };
    private static readonly string[] AuthWallMarkers = {
        "登录 Google 账号", "使用 Google 账号登录", "选择账号", "Sign in to Gemini", "Sign in with Google", "Choose an account"
    };
    private static readonly string[] RateLimitMarkers = {
        "已达到上限", "达到使用限制", "请求过多", "请稍后再试", "已超出配额",
        "You've reached your limit", "reached your usage limit", "Too many requests", "Try again later", "rate limit", "quota exceeded"
    };

    static int Main(string[] args)
    {
        Console.OutputEncoding = Encoding.UTF8;
        if (args.Length == 0)
        {
            WriteJsonError(ERR_ARGS, "Missing subcommand. Expected: check | ensure-task-mode | new-chat | list-chats | select-chat | dispatch | dispatch-watch | poll-state | stop | click-confirm | dump");
            return ERR_ARGS;
        }

        string cmd = args[0].ToLowerInvariant();
        var opts = ParseOptions(args, 1);

        try
        {
            switch (cmd)
            {
                case "check":
                    return CmdCheck();
                case "ensure-task-mode":
                    return CmdEnsureTaskMode();
                case "new-chat":
                    return CmdNewChat(GetBool(opts, "require-task-mode", true));
                case "list-chats":
                    return CmdListChats();
                case "select-chat":
                    return CmdSelectChat(GetStr(opts, "title", ""));
                case "dispatch":
                    return CmdDispatch(
                        GetStr(opts, "prompt-file", ""),
                        GetBool(opts, "new-chat", true),
                        GetBool(opts, "require-task-mode", true),
                        GetBool(opts, "dry-run", false)
                    );
                case "dispatch-watch":
                    return CmdDispatchWatch(
                        GetStr(opts, "prompt-file", ""),
                        GetStr(opts, "mode", "file"),
                        GetStr(opts, "result-file", ""),
                        GetBool(opts, "new-chat", true),
                        GetBool(opts, "require-task-mode", true),
                        GetDouble(opts, "timeout-sec", 900.0),
                        GetInt(opts, "poll-ms", 180)
                    );
                case "poll-state":
                    return CmdPollState();
                case "stop":
                    return CmdStop();
                case "click-confirm":
                    return CmdClickConfirm(GetStr(opts, "button", ""));
                case "dump":
                    return CmdDump();
                default:
                    WriteJsonError(ERR_ARGS, "Unknown subcommand: " + cmd);
                    return ERR_ARGS;
            }
        }
        catch (Exception ex)
        {
            WriteJsonError(1, ex.GetType().Name + ": " + ex.Message);
            return 1;
        }
    }

    private static IUIAutomation2 CreateUiaNoFocus()
    {
        IUIAutomation2 uia = new CUIAutomation8();
        // Prevent UIA from calling SetFocus() and pulling Gemini.exe across desktops or over active windows.
        uia.AutoSetFocus = 0;
        return uia;
    }

    private static bool TryFindGeminiWindow(out IntPtr hwnd, out int pid, out bool minimized, out int cloaked)
    {
        hwnd = IntPtr.Zero;
        pid = 0;
        minimized = false;
        cloaked = 0;

        foreach (var p in Process.GetProcessesByName("Gemini"))
        {
            if (p.MainWindowHandle != IntPtr.Zero)
            {
                hwnd = p.MainWindowHandle;
                pid = p.Id;
                minimized = IsIconic(hwnd);
                DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, out cloaked, 4);
                return true;
            }
        }
        return false;
    }

    private static IUIAutomationElement GetRoot(IUIAutomation2 uia, IntPtr hwnd)
    {
        var root = uia.ElementFromHandle(hwnd);
        var condBtn = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_ButtonControlTypeId);
        var btns = root.FindAll(TreeScope.TreeScope_Descendants, condBtn);
        if (btns == null || btns.Length <= 5)
        {
            Thread.Sleep(150);
        }
        return root;
    }

    private static void MeasureGeminiMemory(out double totalMb, out int procCount)
    {
        long totalBytes = 0;
        procCount = 0;
        foreach (var p in Process.GetProcessesByName("Gemini"))
        {
            procCount++;
            try
            {
                totalBytes += p.WorkingSet64;
            }
            catch
            {
            }
            finally
            {
                try { p.Dispose(); } catch { }
            }
        }
        totalMb = Math.Round(totalBytes / (1024.0 * 1024.0), 1);
    }

    private static void ScanButtonsOnce(
        IUIAutomation2 uia,
        IUIAutomationElement root,
        out IUIAutomationElement stopBtn,
        out List<string> confirmButtons)
    {
        stopBtn = null;
        confirmButtons = new List<string>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var cond = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_ButtonControlTypeId);
        var btns = root.FindAll(TreeScope.TreeScope_Descendants, cond);
        if (btns == null) return;
        for (int i = 0; i < btns.Length; i++)
        {
            var el = btns.GetElement(i);
            string nm = SafeName(el).Trim();
            if (string.IsNullOrEmpty(nm)) continue;

            if (stopBtn == null)
            {
                foreach (var s in StopBtnNames)
                {
                    if (nm.IndexOf(s, StringComparison.OrdinalIgnoreCase) >= 0)
                    {
                        stopBtn = el;
                        break;
                    }
                }
            }

            if (ArrayContainsIgnoreCase(ConfirmAllowedButtons, nm))
            {
                bool enabled = false;
                try { enabled = (el.CurrentIsEnabled != 0); } catch { enabled = false; }
                if (enabled && seen.Add(nm))
                {
                    confirmButtons.Add(nm);
                }
            }
        }
    }

    private static IUIAutomationElement FindEditor(IUIAutomation2 uia, IUIAutomationElement root)
    {
        var cond = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_EditControlTypeId);
        var edits = root.FindAll(TreeScope.TreeScope_Descendants, cond);
        if (edits == null) return null;
        for (int i = 0; i < edits.Length; i++)
        {
            var el = edits.GetElement(i);
            string cls = SafeClass(el);
            string name = SafeName(el);
            if (cls.IndexOf("ql-editor", StringComparison.OrdinalIgnoreCase) >= 0
                || name.IndexOf("Gemini", StringComparison.OrdinalIgnoreCase) >= 0
                || name.IndexOf("提示", StringComparison.OrdinalIgnoreCase) >= 0
                || name.IndexOf("prompt", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                return el;
            }
        }
        return null;
    }

    private static IUIAutomationElement FindButtonByNames(IUIAutomation2 uia, IUIAutomationElement root, string[] names, bool substringMatch)
    {
        var cond = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_ButtonControlTypeId);
        var btns = root.FindAll(TreeScope.TreeScope_Descendants, cond);
        if (btns == null) return null;
        for (int i = 0; i < btns.Length; i++)
        {
            var el = btns.GetElement(i);
            string nm = SafeName(el).Trim();
            foreach (var target in names)
            {
                if (!substringMatch && string.Equals(nm, target, StringComparison.OrdinalIgnoreCase))
                    return el;
                if (substringMatch && nm.IndexOf(target, StringComparison.OrdinalIgnoreCase) >= 0)
                    return el;
            }
        }
        return null;
    }

    private static IUIAutomationElement FindHyperlinkOrButtonByNames(IUIAutomation2 uia, IUIAutomationElement root, string[] names)
    {
        var c1 = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_HyperlinkControlTypeId);
        var c2 = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_ButtonControlTypeId);
        var cond = uia.CreateOrCondition(c1, c2);
        var els = root.FindAll(TreeScope.TreeScope_Descendants, cond);
        if (els == null) return null;
        for (int i = 0; i < els.Length; i++)
        {
            var el = els.GetElement(i);
            string nm = SafeName(el).Trim();
            foreach (var target in names)
            {
                if (string.Equals(nm, target, StringComparison.OrdinalIgnoreCase))
                    return el;
            }
        }
        return null;
    }

    private static string ReadEditorValue(IUIAutomationElement edit)
    {
        if (edit == null) return "";
        try
        {
            var obj = edit.GetCurrentPattern(UIA_PatternIds.UIA_ValuePatternId);
            if (obj == null) return "";
            var vp = (IUIAutomationValuePattern)obj;
            return (vp.CurrentValue ?? "").Trim();
        }
        catch
        {
            return "";
        }
    }

    private static string GetToggleState(IUIAutomationElement btn)
    {
        if (btn == null) return "missing";
        try
        {
            var obj = btn.GetCurrentPattern(UIA_PatternIds.UIA_TogglePatternId);
            if (obj == null) return "no_toggle";
            var tp = (IUIAutomationTogglePattern)obj;
            switch (tp.CurrentToggleState)
            {
                case ToggleState.ToggleState_On: return "on";
                case ToggleState.ToggleState_Off: return "off";
                default: return "indeterminate";
            }
        }
        catch
        {
            return "error";
        }
    }

    private static bool IsTaskPlaceholder(string text)
    {
        foreach (var p in TaskPlaceholders)
        {
            if (text.IndexOf(p, StringComparison.OrdinalIgnoreCase) >= 0) return true;
        }
        return false;
    }

    private static bool IsBlankPlaceholder(string text)
    {
        if (string.IsNullOrEmpty(text)) return true;
        foreach (var p in BlankPlaceholders)
        {
            if (text.IndexOf(p, StringComparison.OrdinalIgnoreCase) >= 0) return true;
        }
        return false;
    }

    private static bool IsCleanBlankLandingPage(IUIAutomation2 uia, IUIAutomationElement root)
    {
        // On a fresh blank landing page, the Chat/Task segmented toggle buttons are visible AND editor is blank.
        var taskBtn = FindButtonByNames(uia, root, TaskBtnNames, false);
        if (taskBtn == null) return false;
        var ed = FindEditor(uia, root);
        if (ed == null) return false;
        return IsBlankPlaceholder(ReadEditorValue(ed));
    }

    private static bool WaitForPageReadyInternal(IUIAutomation2 uia, IUIAutomationElement root, IntPtr hwnd, int maxWaitMs, out bool waitedForReload)
    {
        waitedForReload = false;
        // Fast path (0ms overhead): page is already hydrated when any core control is present.
        if (FindEditor(uia, root) != null || FindButtonByNames(uia, root, TaskBtnNames, false) != null || FindHyperlinkOrButtonByNames(uia, root, NewChatNames) != null)
            return true;

        // Cold reload / blank screen after long background idle in Virtual Desktop 2:
        // gently poke window message pump with zero-focus WM_NULL and wait for Electron DOM hydration.
        waitedForReload = true;
        var sw = Stopwatch.StartNew();
        long lastPokeMs = -3000;
        while (sw.ElapsedMilliseconds < maxWaitMs)
        {
            if (sw.ElapsedMilliseconds - lastPokeMs >= 2000)
            {
                try { PostMessage(hwnd, WM_NULL, IntPtr.Zero, IntPtr.Zero); } catch { }
                lastPokeMs = sw.ElapsedMilliseconds;
            }
            Thread.Sleep(250);
            if (FindEditor(uia, root) != null || FindButtonByNames(uia, root, TaskBtnNames, false) != null || FindHyperlinkOrButtonByNames(uia, root, NewChatNames) != null)
            {
                // Brief settle window so freshly mounted Electron SPA controls finish binding handlers.
                Thread.Sleep(350);
                return true;
            }
        }
        return false;
    }

    private static bool NavigateToCleanNewChatInternal(IUIAutomation2 uia, IUIAutomationElement root, int maxWaitMs)
    {
        var newChatEl = FindHyperlinkOrButtonByNames(uia, root, NewChatNames);
        if (newChatEl == null) return false;
        try
        {
            var invNew = (IUIAutomationInvokePattern)newChatEl.GetCurrentPattern(UIA_PatternIds.UIA_InvokePatternId);
            invNew.Invoke();
        }
        catch
        {
            return false;
        }

        // Wait for SPA navigation to settle on a genuinely blank landing page WITH the Task toggle visible
        // (avoids breaking early on the stale pre-navigation editor of the previous conversation).
        Thread.Sleep(250);
        var sw = Stopwatch.StartNew();
        while (sw.ElapsedMilliseconds < maxWaitMs)
        {
            var edNow = FindEditor(uia, root);
            if (edNow != null && IsBlankPlaceholder(ReadEditorValue(edNow)) && FindButtonByNames(uia, root, TaskBtnNames, false) != null)
                return true;
            Thread.Sleep(80);
        }
        return FindButtonByNames(uia, root, TaskBtnNames, false) != null;
    }

    private static bool TryActivateTaskButton(IUIAutomationElement taskBtn, out string err)
    {
        err = "";
        try
        {
            var tpObj = taskBtn.GetCurrentPattern(UIA_PatternIds.UIA_TogglePatternId);
            if (tpObj != null)
            {
                ((IUIAutomationTogglePattern)tpObj).Toggle();
                return true;
            }
        }
        catch (Exception ex)
        {
            err = "toggle_failed:" + ex.Message;
        }

        try
        {
            var invObj = taskBtn.GetCurrentPattern(UIA_PatternIds.UIA_InvokePatternId);
            if (invObj != null)
            {
                ((IUIAutomationInvokePattern)invObj).Invoke();
                return true;
            }
        }
        catch (Exception ex)
        {
            err = string.IsNullOrEmpty(err) ? ("invoke_failed:" + ex.Message) : (err + ";invoke_failed:" + ex.Message);
        }

        if (string.IsNullOrEmpty(err)) err = "no_toggle_or_invoke_pattern";
        return false;
    }

    private static bool EnsureTaskModeInternal(IUIAutomation2 uia, IUIAutomationElement root, out string detail)
    {
        var taskBtn = FindButtonByNames(uia, root, TaskBtnNames, false);
        if (taskBtn == null)
        {
            var edCheck = FindEditor(uia, root);
            string ph = ReadEditorValue(edCheck);
            if (IsTaskPlaceholder(ph))
            {
                detail = "already_in_task_thread";
                return true;
            }

            // Wait briefly in case the landing page just hydrated and the Chat/Task toggle is still mounting.
            var swWait = Stopwatch.StartNew();
            while (swWait.ElapsedMilliseconds < 4000)
            {
                Thread.Sleep(100);
                taskBtn = FindButtonByNames(uia, root, TaskBtnNames, false);
                if (taskBtn != null) break;
                var edNow = FindEditor(uia, root);
                if (IsTaskPlaceholder(ReadEditorValue(edNow)))
                {
                    detail = "already_in_task_thread";
                    return true;
                }
            }

            // Fallback: if we landed on an existing non-task chat page where Task toggle is absent, open New chat once.
            if (taskBtn == null && NavigateToCleanNewChatInternal(uia, root, 10000))
            {
                taskBtn = FindButtonByNames(uia, root, TaskBtnNames, false);
            }

            if (taskBtn == null)
            {
                detail = "task_button_not_found";
                return false;
            }
        }

        string st = GetToggleState(taskBtn);
        if (st == "on")
        {
            detail = "already_on";
            return true;
        }

        // Up to 2 bounded click attempts (guards against freshly-hydrated Electron controls dropping the first toggle).
        string lastErr = "toggle_verify_timeout";
        for (int round = 0; round < 2; round++)
        {
            var btnCur = round == 0 ? taskBtn : FindButtonByNames(uia, root, TaskBtnNames, false);
            if (btnCur == null)
            {
                var edNow = FindEditor(uia, root);
                if (IsTaskPlaceholder(ReadEditorValue(edNow)))
                {
                    detail = "switched_to_on";
                    return true;
                }
                lastErr = "task_button_disappeared";
                break;
            }

            if (GetToggleState(btnCur) == "on")
            {
                detail = round == 0 ? "already_on" : "switched_to_on_retry";
                return true;
            }

            string clickErr;
            if (!TryActivateTaskButton(btnCur, out clickErr))
            {
                lastErr = clickErr;
                Thread.Sleep(150);
                continue;
            }

            for (int attempt = 0; attempt < 20; attempt++)
            {
                Thread.Sleep(100);
                var refreshedBtn = FindButtonByNames(uia, root, TaskBtnNames, false);
                string nowSt = GetToggleState(refreshedBtn);
                var ed = FindEditor(uia, root);
                string val = ReadEditorValue(ed);
                if (nowSt == "on" && (IsTaskPlaceholder(val) || val.Length == 0 || attempt >= 5))
                {
                    detail = round == 0 ? "switched_to_on" : "switched_to_on_retry";
                    return true;
                }
            }
        }

        detail = lastErr;
        return false;
    }

    private static string ExtractAllVisibleText(IUIAutomation2 uia, IUIAutomationElement root, int maxChars)
    {
        var condText = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_TextControlTypeId);
        var texts = root.FindAll(TreeScope.TreeScope_Descendants, condText);
        if (texts == null) return "";
        var chunks = new List<string>(texts.Length);
        int totalChars = 0;
        for (int i = 0; i < texts.Length && totalChars < maxChars; i++)
        {
            string t = SafeName(texts.GetElement(i)).Trim();
            if (t.Length > 0)
            {
                chunks.Add(t);
                totalChars += t.Length + 1;
            }
        }
        return string.Join("\n", chunks.ToArray());
    }

    private static string ExtractLatestAssistantReply(string fullText)
    {
        if (string.IsNullOrEmpty(fullText)) return "";
        int bestIdx = -1;
        int markerLen = 0;
        foreach (var marker in ReplyMarkers)
        {
            int idx = fullText.LastIndexOf(marker, StringComparison.Ordinal);
            if (idx > bestIdx)
            {
                bestIdx = idx;
                markerLen = marker.Length;
            }
        }
        if (bestIdx < 0) return "";
        string reply = fullText.Substring(bestIdx + markerLen).Trim();
        // Trim common trailing footer disclaimers added below the response.
        string[] footers = { "\n描述任务", "\n问问 Gemini", "\nGemini 是一款 AI 工具", "\nGemini can make mistakes" };
        foreach (var f in footers)
        {
            int fi = reply.IndexOf(f, StringComparison.Ordinal);
            if (fi > 0) reply = reply.Substring(0, fi).Trim();
        }
        return reply;
    }

    private static bool TextEndsWithDone(string text)
    {
        if (string.IsNullOrWhiteSpace(text)) return false;
        var lines = text.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
        for (int i = lines.Length - 1; i >= 0; i--)
        {
            string ln = lines[i].Trim();
            if (ln.Length == 0) continue;
            return string.Equals(ln, "DONE", StringComparison.Ordinal);
        }
        return false;
    }

    private static bool FileEndsWithDone(string path)
    {
        if (string.IsNullOrWhiteSpace(path) || !File.Exists(path)) return false;
        try
        {
            return TextEndsWithDone(File.ReadAllText(path, Encoding.UTF8));
        }
        catch
        {
            return false;
        }
    }

    private static int SubmitPromptInternal(
        IUIAutomation2 uia,
        IUIAutomationElement root,
        IntPtr hwnd,
        string prompt,
        bool newChat,
        bool requireTaskMode,
        bool dryRun,
        out int readbackLen,
        out bool fgUnchanged,
        out int cloakedAfter,
        out string errMsg)
    {
        readbackLen = 0;
        fgUnchanged = true;
        cloakedAfter = 0;
        errMsg = "";

        IntPtr fgBefore = GetForegroundWindow();

        bool waitedReload;
        if (!WaitForPageReadyInternal(uia, root, hwnd, 20000, out waitedReload))
        {
            fgUnchanged = (GetForegroundWindow() == fgBefore);
            DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, out cloakedAfter, 4);
            errMsg = "Gemini page stayed blank/unresponsive for 20s (page_blank_timeout).";
            return ERR_INPUT_SUBMIT;
        }

        if (newChat && !IsCleanBlankLandingPage(uia, root))
        {
            NavigateToCleanNewChatInternal(uia, root, 12000);
        }

        if (requireTaskMode)
        {
            string taskDetail;
            if (!EnsureTaskModeInternal(uia, root, out taskDetail))
            {
                errMsg = "Hard gate blocked dispatch: not in Task mode (" + taskDetail + ")";
                return ERR_TASK_MODE;
            }
        }

        var busyStop = FindButtonByNames(uia, root, StopBtnNames, true);
        if (busyStop != null)
        {
            errMsg = "Current conversation has an active Stop button; refusing to interrupt.";
            return ERR_BUSY;
        }

        var edit = FindEditor(uia, root);
        if (edit == null)
        {
            errMsg = "Input editor (ql-editor) not found.";
            return ERR_INPUT_SUBMIT;
        }

        var vp = (IUIAutomationValuePattern)edit.GetCurrentPattern(UIA_PatternIds.UIA_ValuePatternId);
        vp.SetValue(prompt);

        IUIAutomationElement sendBtn = null;
        for (int i = 0; i < 80; i++)
        {
            Thread.Sleep(50);
            if (i == 25)
            {
                var freshEd = FindEditor(uia, root);
                if (freshEd != null && IsBlankPlaceholder(ReadEditorValue(freshEd)))
                {
                    edit = freshEd;
                    vp = (IUIAutomationValuePattern)edit.GetCurrentPattern(UIA_PatternIds.UIA_ValuePatternId);
                    vp.SetValue(prompt);
                }
            }
            sendBtn = FindButtonByNames(uia, root, SendBtnNames, false);
            if (sendBtn != null && sendBtn.CurrentIsEnabled != 0)
                break;
        }

        if (sendBtn == null || sendBtn.CurrentIsEnabled == 0)
        {
            try { vp.SetValue(""); } catch { }
            errMsg = "Send button did not enable after ValuePattern.SetValue.";
            return ERR_INPUT_SUBMIT;
        }

        if (dryRun)
        {
            readbackLen = ReadEditorValue(edit).Length;
            try { vp.SetValue(""); } catch { }
            Thread.Sleep(100);
            var edAfterClear = FindEditor(uia, root);
            if (edAfterClear != null && !IsBlankPlaceholder(ReadEditorValue(edAfterClear)))
            {
                try
                {
                    var vpClear = (IUIAutomationValuePattern)edAfterClear.GetCurrentPattern(UIA_PatternIds.UIA_ValuePatternId);
                    vpClear.SetValue("");
                }
                catch { }
                Thread.Sleep(80);
            }
            fgUnchanged = (GetForegroundWindow() == fgBefore);
            DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, out cloakedAfter, 4);
            return 0;
        }

        var invSend = (IUIAutomationInvokePattern)sendBtn.GetCurrentPattern(UIA_PatternIds.UIA_InvokePatternId);
        invSend.Invoke();

        bool submitted = false;
        for (int i = 0; i < 60; i++)
        {
            Thread.Sleep(40);
            var stopNow = FindButtonByNames(uia, root, StopBtnNames, true);
            string curText = ReadEditorValue(edit);
            if (stopNow != null || curText.Length < Math.Min(12, prompt.Length) || IsBlankPlaceholder(curText))
            {
                submitted = true;
                break;
            }
        }

        fgUnchanged = (GetForegroundWindow() == fgBefore);
        DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, out cloakedAfter, 4);

        if (!submitted)
        {
            errMsg = "Submit click did not clear editor or trigger generation.";
            return ERR_INPUT_SUBMIT;
        }
        return 0;
    }

    private static int CmdCheck()
    {
        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked))
        {
            WriteJsonError(ERR_NO_WINDOW, "Gemini.exe window not found. Please launch Gemini desktop app.");
            return ERR_NO_WINDOW;
        }

        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);
        var edit = FindEditor(uia, root);
        IUIAutomationElement taskBtn = null;
        IUIAutomationElement chatBtn = null;
        IUIAutomationElement stopBtn = null;
        IUIAutomationElement sendBtn = null;
        var condBtn = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_ButtonControlTypeId);
        var btns = root.FindAll(TreeScope.TreeScope_Descendants, condBtn);
        if (btns != null)
        {
            for (int i = 0; i < btns.Length; i++)
            {
                var el = btns.GetElement(i);
                string nm = SafeName(el).Trim();
                if (string.IsNullOrEmpty(nm)) continue;
                if (taskBtn == null && ArrayContainsIgnoreCase(TaskBtnNames, nm)) taskBtn = el;
                if (chatBtn == null && ArrayContainsIgnoreCase(ChatBtnNames, nm)) chatBtn = el;
                if (sendBtn == null && ArrayContainsIgnoreCase(SendBtnNames, nm)) sendBtn = el;
                if (stopBtn == null)
                {
                    foreach (var s in StopBtnNames)
                    {
                        if (nm.IndexOf(s, StringComparison.OrdinalIgnoreCase) >= 0) { stopBtn = el; break; }
                    }
                }
            }
        }

        double memMb; int procCount;
        MeasureGeminiMemory(out memMb, out procCount);
        bool memWarn = memMb >= 2048.0;

        string taskState = GetToggleState(taskBtn);
        string chatState = GetToggleState(chatBtn);
        string editorVal = ReadEditorValue(edit);
        bool isTaskMode = taskState == "on" || IsTaskPlaceholder(editorVal);

        var sb = new StringBuilder();
        sb.Append("{");
        sb.Append("\"ok\":true,");
        sb.AppendFormat("\"pid\":{0},", pid);
        sb.AppendFormat("\"hwnd\":{0},", hwnd.ToInt64());
        sb.AppendFormat("\"minimized\":{0},", minimized ? "true" : "false");
        sb.AppendFormat("\"cloaked\":{0},", cloaked);
        sb.AppendFormat("\"in_other_virtual_desktop\":{0},", (cloaked == 2) ? "true" : "false");
        sb.AppendFormat("\"editor_found\":{0},", (edit != null) ? "true" : "false");
        sb.AppendFormat("\"editor_placeholder\":{0},", JsonStr(Truncate(editorVal, 80)));
        sb.AppendFormat("\"task_button_state\":{0},", JsonStr(taskState));
        sb.AppendFormat("\"chat_button_state\":{0},", JsonStr(chatState));
        sb.AppendFormat("\"is_task_mode\":{0},", isTaskMode ? "true" : "false");
        sb.AppendFormat("\"busy\":{0},", (stopBtn != null) ? "true" : "false");
        sb.AppendFormat("\"send_button_ready\":{0},", (sendBtn != null && sendBtn.CurrentIsEnabled != 0) ? "true" : "false");
        sb.AppendFormat(CultureInfo.InvariantCulture, "\"gemini_memory_mb\":{0:0.0},", memMb);
        sb.AppendFormat("\"process_count\":{0},", procCount);
        sb.AppendFormat("\"memory_warning\":{0}", memWarn ? "true" : "false");
        sb.Append("}");
        Console.WriteLine(sb.ToString());
        return minimized ? ERR_NO_WINDOW : 0;
    }

    private static int CmdEnsureTaskMode()
    {
        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked) || minimized)
        {
            WriteJsonError(ERR_NO_WINDOW, minimized ? "Gemini.exe is minimized; restore it (can remain in Virtual Desktop 2)." : "Gemini.exe window not found.");
            return ERR_NO_WINDOW;
        }

        IntPtr fgBefore = GetForegroundWindow();
        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);
        bool waitedReload;
        if (!WaitForPageReadyInternal(uia, root, hwnd, 20000, out waitedReload))
        {
            WriteJsonError(ERR_TASK_MODE, "Gemini page stayed blank/unresponsive for 20s (page_blank_timeout).");
            return ERR_TASK_MODE;
        }
        string detail;
        bool ok = EnsureTaskModeInternal(uia, root, out detail);
        IntPtr fgAfter = GetForegroundWindow();

        if (!ok)
        {
            WriteJsonError(ERR_TASK_MODE, "Failed to switch to Task mode: " + detail);
            return ERR_TASK_MODE;
        }

        Console.WriteLine("{\"ok\":true,\"detail\":" + JsonStr(detail) + ",\"waited_for_reload\":" + (waitedReload ? "true" : "false") + ",\"foreground_unchanged\":" + (fgBefore == fgAfter ? "true" : "false") + "}");
        return 0;
    }

    private static int CmdNewChat(bool requireTaskMode)
    {
        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked) || minimized)
        {
            WriteJsonError(ERR_NO_WINDOW, minimized ? "Gemini.exe is minimized." : "Gemini.exe not found.");
            return ERR_NO_WINDOW;
        }

        IntPtr fgBefore = GetForegroundWindow();
        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);
        bool waitedReload;
        if (!WaitForPageReadyInternal(uia, root, hwnd, 20000, out waitedReload))
        {
            WriteJsonError(ERR_TASK_MODE, "Gemini page stayed blank/unresponsive for 20s (page_blank_timeout).");
            return ERR_TASK_MODE;
        }

        if (!IsCleanBlankLandingPage(uia, root))
        {
            if (!NavigateToCleanNewChatInternal(uia, root, 12000))
            {
                WriteJsonError(ERR_TASK_MODE, "New chat navigation timed out or button not found in sidebar.");
                return ERR_TASK_MODE;
            }
        }

        string taskDetail = "skipped";
        if (requireTaskMode)
        {
            if (!EnsureTaskModeInternal(uia, root, out taskDetail))
            {
                WriteJsonError(ERR_TASK_MODE, "Opened new chat but failed to confirm Task mode: " + taskDetail);
                return ERR_TASK_MODE;
            }
        }

        IntPtr fgAfter = GetForegroundWindow();
        Console.WriteLine("{\"ok\":true,\"task_mode\":" + JsonStr(taskDetail) + ",\"waited_for_reload\":" + (waitedReload ? "true" : "false") + ",\"foreground_unchanged\":" + (fgBefore == fgAfter ? "true" : "false") + "}");
        return 0;
    }

    private static bool ArrayContainsIgnoreCase(string[] items, string target)
    {
        if (string.IsNullOrEmpty(target)) return false;
        foreach (var it in items)
        {
            if (string.Equals(it, target, StringComparison.OrdinalIgnoreCase)) return true;
        }
        return false;
    }

    private static List<string> FindConfirmButtons(IUIAutomation2 uia, IUIAutomationElement root)
    {
        var result = new List<string>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var cond = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_ButtonControlTypeId);
        var btns = root.FindAll(TreeScope.TreeScope_Descendants, cond);
        if (btns == null) return result;
        for (int i = 0; i < btns.Length; i++)
        {
            var el = btns.GetElement(i);
            try
            {
                if (el.CurrentIsEnabled == 0) continue;
            }
            catch
            {
                continue;
            }
            string nm = SafeName(el).Trim();
            if (ArrayContainsIgnoreCase(ConfirmAllowedButtons, nm) && seen.Add(nm))
            {
                result.Add(nm);
            }
        }
        return result;
    }

    private static bool DetectConfirmCard(string visibleText, List<string> confirmButtons, out string excerpt)
    {
        excerpt = "";
        int hitIdx = -1;
        if (!string.IsNullOrEmpty(visibleText))
        {
            foreach (var marker in ConfirmCardMarkers)
            {
                int idx = visibleText.LastIndexOf(marker, StringComparison.OrdinalIgnoreCase);
                if (idx > hitIdx) hitIdx = idx;
            }
        }

        bool hasPos = false;
        bool hasNeg = false;
        if (confirmButtons != null)
        {
            foreach (var b in confirmButtons)
            {
                if (ArrayContainsIgnoreCase(ConfirmPositiveButtons, b)) hasPos = true;
                if (ArrayContainsIgnoreCase(ConfirmNegativeButtons, b)) hasNeg = true;
            }
        }

        bool hasAnyConfirmBtn = (confirmButtons != null && confirmButtons.Count > 0);
        bool detected = (hasPos && hasNeg) || (hasAnyConfirmBtn && hitIdx >= 0);
        if (!detected) return false;

        if (!string.IsNullOrEmpty(visibleText))
        {
            if (hitIdx >= 0)
            {
                int start = Math.Max(0, hitIdx - 450);
                int len = Math.Min(1200, visibleText.Length - start);
                excerpt = visibleText.Substring(start, len).Trim();
            }
            else
            {
                int start = Math.Max(0, visibleText.Length - 1200);
                excerpt = visibleText.Substring(start).Trim();
            }
        }
        return true;
    }

    private static void DetectSafetyState(string visibleText, bool hasEditor, out string safetyState, out string safetyReason)
    {
        safetyState = "ok";
        safetyReason = "";
        if (string.IsNullOrEmpty(visibleText)) return;

        foreach (var m in CaptchaMarkers)
        {
            if (visibleText.IndexOf(m, StringComparison.OrdinalIgnoreCase) >= 0)
            {
                safetyState = "captcha";
                safetyReason = "Detected captcha/human-verification marker: " + m;
                return;
            }
        }

        if (!hasEditor)
        {
            foreach (var m in AuthWallMarkers)
            {
                if (visibleText.IndexOf(m, StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    safetyState = "auth_wall";
                    safetyReason = "Input editor missing and auth-wall marker detected: " + m;
                    return;
                }
            }
        }

        string tail = visibleText.Length > 2000 ? visibleText.Substring(visibleText.Length - 2000) : visibleText;
        foreach (var m in RateLimitMarkers)
        {
            if (tail.IndexOf(m, StringComparison.OrdinalIgnoreCase) >= 0)
            {
                safetyState = "rate_limited";
                safetyReason = "Detected rate-limit/quota marker in recent UI text: " + m;
                return;
            }
        }
    }

    private static List<string> ListSidebarChatTitles(IUIAutomation2 uia, IUIAutomationElement root)
    {
        var chats = new List<string>();
        var cond = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_HyperlinkControlTypeId);
        var links = root.FindAll(TreeScope.TreeScope_Descendants, cond);
        var skip = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "发起新对话", "New chat", "库", "Library", "已安排", "Scheduled", "自定义", "Customize",
            "新建笔记本", "New notebook", "Gemini – 发起新对话"
        };

        if (links != null)
        {
            for (int i = 0; i < links.Length; i++)
            {
                var el = links.GetElement(i);
                string nm = SafeName(el).Trim();
                if (string.IsNullOrEmpty(nm) || skip.Contains(nm) || nm.StartsWith("Google 账号", StringComparison.OrdinalIgnoreCase) || nm.StartsWith("Google Account", StringComparison.OrdinalIgnoreCase))
                    continue;
                chats.Add(nm);
            }
        }
        return chats;
    }

    private static int CmdListChats()
    {
        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked) || minimized)
        {
            WriteJsonError(ERR_NO_WINDOW, "Gemini.exe unavailable or minimized.");
            return ERR_NO_WINDOW;
        }

        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);
        var chats = ListSidebarChatTitles(uia, root);

        Console.WriteLine("{\"ok\":true,\"chats\":" + JsonStrArray(chats) + "}");
        return 0;
    }

    private static bool TryFindAndInvokeChatLink(IUIAutomation2 uia, IUIAutomationElement root, string titleSubstr, out string matchedTitle)
    {
        matchedTitle = "";
        var cond = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_HyperlinkControlTypeId);
        var links = root.FindAll(TreeScope.TreeScope_Descendants, cond);
        if (links == null) return false;
        for (int i = 0; i < links.Length; i++)
        {
            var el = links.GetElement(i);
            string nm = SafeName(el).Trim();
            if (nm.IndexOf(titleSubstr, StringComparison.OrdinalIgnoreCase) >= 0)
            {
                var invObj = el.GetCurrentPattern(UIA_PatternIds.UIA_InvokePatternId);
                if (invObj == null) continue;
                var inv = (IUIAutomationInvokePattern)invObj;
                try
                {
                    inv.Invoke();
                }
                catch
                {
                    try
                    {
                        var sipObj = el.GetCurrentPattern(UIA_PatternIds.UIA_ScrollItemPatternId);
                        if (sipObj != null)
                        {
                            ((IUIAutomationScrollItemPattern)sipObj).ScrollIntoView();
                            Thread.Sleep(80);
                        }
                        inv.Invoke();
                    }
                    catch
                    {
                        continue;
                    }
                }
                Thread.Sleep(250);
                matchedTitle = nm;
                return true;
            }
        }
        return false;
    }

    private static IUIAutomationScrollPattern TryFindScrollableSidebarContainer(IUIAutomation2 uia, IUIAutomationElement root)
    {
        try
        {
            var cond = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_HyperlinkControlTypeId);
            var links = root.FindAll(TreeScope.TreeScope_Descendants, cond);
            if (links == null || links.Length == 0) return null;
            var walker = uia.RawViewWalker;
            int maxProbe = Math.Min(links.Length, 4);
            for (int i = 0; i < maxProbe; i++)
            {
                var cur = links.GetElement(i);
                for (int depth = 0; depth < 12 && cur != null; depth++)
                {
                    object spObj = null;
                    try { spObj = cur.GetCurrentPattern(UIA_PatternIds.UIA_ScrollPatternId); } catch { }
                    if (spObj != null)
                    {
                        var sp = (IUIAutomationScrollPattern)spObj;
                        if (sp.CurrentVerticallyScrollable != 0)
                            return sp;
                    }
                    try { cur = walker.GetParentElement(cur); } catch { cur = null; }
                }
            }
        }
        catch { }
        return null;
    }

    private static int CmdSelectChat(string titleSubstr)
    {
        if (string.IsNullOrWhiteSpace(titleSubstr))
        {
            WriteJsonError(ERR_ARGS, "Missing --title");
            return ERR_ARGS;
        }

        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked) || minimized)
        {
            WriteJsonError(ERR_NO_WINDOW, "Gemini.exe unavailable or minimized.");
            return ERR_NO_WINDOW;
        }

        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);

        // Fast path: identical to v2.2 behavior (scan currently materialized links).
        string matched;
        if (TryFindAndInvokeChatLink(uia, root, titleSubstr, out matched))
        {
            Console.WriteLine("{\"ok\":true,\"selected\":" + JsonStr(matched) + ",\"scrolled\":false}");
            return 0;
        }

        // Slow fallback: only if fast path missed AND sidebar ancestor actually exposes vertical ScrollPattern.
        var sp = TryFindScrollableSidebarContainer(uia, root);
        if (sp != null)
        {
            double origPct = -1.0;
            try { origPct = sp.CurrentVerticalScrollPercent; } catch { }
            bool found = false;
            try
            {
                double[] stops = new double[] { 0.0, 20.0, 40.0, 60.0, 80.0, 100.0 };
                foreach (double pct in stops)
                {
                    try { sp.SetScrollPercent(-1.0, pct); } catch { break; }
                    Thread.Sleep(120);
                    if (TryFindAndInvokeChatLink(uia, root, titleSubstr, out matched))
                    {
                        found = true;
                        Console.WriteLine("{\"ok\":true,\"selected\":" + JsonStr(matched) + ",\"scrolled\":true}");
                        return 0;
                    }
                }
            }
            finally
            {
                if (!found && origPct >= 0.0 && origPct <= 100.0)
                {
                    try { sp.SetScrollPercent(-1.0, origPct); } catch { }
                }
            }
        }

        WriteJsonError(ERR_INPUT_SUBMIT, "Chat not found matching: " + titleSubstr);
        return ERR_INPUT_SUBMIT;
    }

    private static int CmdDispatch(string promptFile, bool newChat, bool requireTaskMode, bool dryRun)
    {
        if (string.IsNullOrWhiteSpace(promptFile) || !File.Exists(promptFile))
        {
            WriteJsonError(ERR_ARGS, "Prompt file not found: " + promptFile);
            return ERR_ARGS;
        }

        string prompt = File.ReadAllText(promptFile, Encoding.UTF8).Trim();
        if (string.IsNullOrEmpty(prompt))
        {
            WriteJsonError(ERR_ARGS, "Prompt file is empty.");
            return ERR_ARGS;
        }

        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked) || minimized)
        {
            WriteJsonError(ERR_NO_WINDOW, minimized ? "Gemini.exe is minimized; restore it (can remain in Virtual Desktop 2)." : "Gemini.exe window not found.");
            return ERR_NO_WINDOW;
        }

        var sw = Stopwatch.StartNew();
        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);
        string chatsTopBefore = "";
        if (!dryRun)
        {
            var chatsBefore = ListSidebarChatTitles(uia, root);
            if (chatsBefore.Count > 0) chatsTopBefore = chatsBefore[0];
        }
        int readbackLen; bool fgUnchanged; int cloakedAfter; string errMsg;
        int rc = SubmitPromptInternal(uia, root, hwnd, prompt, newChat, requireTaskMode, dryRun, out readbackLen, out fgUnchanged, out cloakedAfter, out errMsg);
        sw.Stop();
        if (rc != 0)
        {
            WriteJsonError(rc, errMsg);
            return rc;
        }

        if (dryRun)
        {
            Console.WriteLine(
                "{\"ok\":true,\"dry_run\":true,\"readback_len\":" + readbackLen +
                ",\"send_button_ready\":true,\"foreground_unchanged\":" + (fgUnchanged ? "true" : "false") +
                ",\"cloaked_after\":" + cloakedAfter + ",\"dispatch_ms\":" + sw.ElapsedMilliseconds + "}"
            );
            return 0;
        }

        var chatsAfter = ListSidebarChatTitles(uia, root);
        string chatsTop = chatsAfter.Count > 0 ? chatsAfter[0] : "";

        Console.WriteLine(
            "{\"ok\":true,\"submitted\":true,\"prompt_chars\":" + prompt.Length +
            ",\"foreground_unchanged\":" + (fgUnchanged ? "true" : "false") +
            ",\"cloaked_after\":" + cloakedAfter + ",\"dispatch_ms\":" + sw.ElapsedMilliseconds +
            ",\"chats_top_before\":" + JsonStr(chatsTopBefore) +
            ",\"chats_top\":" + JsonStr(chatsTop) + "}"
        );
        return 0;
    }

    /// <summary>
    /// High-speed single-process dispatch + watch:
    /// Avoids repeated .NET CLR cold-starts and 4-second polling sleeps.
    /// Returns within ~150-200ms of DONE appearing in result.md or assistant reply.
    /// </summary>
    private static int CmdDispatchWatch(
        string promptFile,
        string mode,
        string resultFile,
        bool newChat,
        bool requireTaskMode,
        double timeoutSec,
        int pollMs)
    {
        if (string.IsNullOrWhiteSpace(promptFile) || !File.Exists(promptFile))
        {
            WriteJsonError(ERR_ARGS, "Prompt file not found: " + promptFile);
            return ERR_ARGS;
        }

        string prompt = File.ReadAllText(promptFile, Encoding.UTF8).Trim();
        if (string.IsNullOrEmpty(prompt))
        {
            WriteJsonError(ERR_ARGS, "Prompt file is empty.");
            return ERR_ARGS;
        }

        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked) || minimized)
        {
            WriteJsonError(ERR_NO_WINDOW, minimized ? "Gemini.exe is minimized; restore it (can remain in Virtual Desktop 2)." : "Gemini.exe window not found.");
            return ERR_NO_WINDOW;
        }

        var totalSw = Stopwatch.StartNew();
        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);

        // Snapshot previous reply before sending so we detect genuinely new output.
        string prevReply = "";
        if (!newChat && mode == "ui")
        {
            prevReply = ExtractLatestAssistantReply(ExtractAllVisibleText(uia, root, 16000));
        }

        int readbackLen; bool fgUnchanged; int cloakedAfter; string errMsg;
        int rc = SubmitPromptInternal(uia, root, hwnd, prompt, newChat, requireTaskMode, false, out readbackLen, out fgUnchanged, out cloakedAfter, out errMsg);
        long dispatchMs = totalSw.ElapsedMilliseconds;
        if (rc != 0)
        {
            WriteJsonError(rc, errMsg);
            return rc;
        }

        int stepMs = Math.Max(80, Math.Min(pollMs, 1000));
        long deadlineMs = (long)(Math.Max(10.0, timeoutSec) * 1000.0);
        bool sawBusy = false;
        int idleAfterReply = 0;
        long lastUiCheckMs = 0;
        string lastReply = "";

        while (totalSw.ElapsedMilliseconds < deadlineMs)
        {
            if (mode == "file")
            {
                // Ultra-fast filesystem check (~0.1ms, zero UIA overhead).
                if (FileEndsWithDone(resultFile))
                {
                    string content = File.ReadAllText(resultFile, Encoding.UTF8);
                    Console.WriteLine(
                        "{\"ok\":true,\"mode\":\"file\",\"dispatch_ms\":" + dispatchMs +
                        ",\"total_ms\":" + totalSw.ElapsedMilliseconds +
                        ",\"foreground_unchanged\":" + (fgUnchanged ? "true" : "false") +
                        ",\"cloaked_after\":" + cloakedAfter +
                        ",\"result\":" + JsonStr(content) + "}"
                    );
                    return 0;
                }

                // Periodically check UI stop button every 2.5s only to detect premature stall.
                if (totalSw.ElapsedMilliseconds - lastUiCheckMs >= 2500)
                {
                    lastUiCheckMs = totalSw.ElapsedMilliseconds;
                    bool busyNow = FindButtonByNames(uia, root, StopBtnNames, true) != null;
                    if (busyNow)
                    {
                        sawBusy = true;
                        idleAfterReply = 0;
                    }
                    else if (sawBusy || totalSw.ElapsedMilliseconds - dispatchMs > 8000)
                    {
                        var confirmBtns = FindConfirmButtons(uia, root);
                        string visibleNow = ExtractAllVisibleText(uia, root, 16000);
                        string safetyStateNow; string safetyReasonNow;
                        DetectSafetyState(visibleNow, FindEditor(uia, root) != null, out safetyStateNow, out safetyReasonNow);
                        if (safetyStateNow != "ok")
                        {
                            Console.WriteLine(
                                "{\"ok\":false,\"code\":" + ERR_SAFETY_BLOCK +
                                ",\"safety_state\":" + JsonStr(safetyStateNow) +
                                ",\"safety_reason\":" + JsonStr(safetyReasonNow) +
                                ",\"error\":" + JsonStr("Safety stop: " + safetyReasonNow) + "}"
                            );
                            return ERR_SAFETY_BLOCK;
                        }
                        string confirmExcerpt;
                        if (DetectConfirmCard(visibleNow, confirmBtns, out confirmExcerpt))
                        {
                            Console.WriteLine(
                                "{\"ok\":false,\"code\":" + ERR_NEEDS_APPROVAL +
                                ",\"needs_approval\":true,\"error\":\"Waiting for human approval on confirmation card.\"" +
                                ",\"confirm_buttons\":" + JsonStrArray(confirmBtns) +
                                ",\"confirm_excerpt\":" + JsonStr(confirmExcerpt) + "}"
                            );
                            return ERR_NEEDS_APPROVAL;
                        }
                        idleAfterReply++;
                        if (idleAfterReply >= 2)
                        {
                            // Final check on file before declaring stalled.
                            if (FileEndsWithDone(resultFile)) continue;
                            WriteJsonError(ERR_STALLED, "Generation stopped before DONE appeared in result.md");
                            return ERR_STALLED;
                        }
                    }
                }
                Thread.Sleep(stepMs);
                continue;
            }

            // UI mode: fast loop checking stop_button and clean assistant reply.
            bool busy = FindButtonByNames(uia, root, StopBtnNames, true) != null;
            if (busy)
            {
                sawBusy = true;
                idleAfterReply = 0;
                Thread.Sleep(stepMs);
                continue;
            }

            // Not busy: inspect safety state and confirmation card first, then latest assistant reply.
            string fullText = ExtractAllVisibleText(uia, root, 16000);
            string uiSafetyState; string uiSafetyReason;
            DetectSafetyState(fullText, FindEditor(uia, root) != null, out uiSafetyState, out uiSafetyReason);
            if (uiSafetyState != "ok")
            {
                Console.WriteLine(
                    "{\"ok\":false,\"code\":" + ERR_SAFETY_BLOCK +
                    ",\"safety_state\":" + JsonStr(uiSafetyState) +
                    ",\"safety_reason\":" + JsonStr(uiSafetyReason) +
                    ",\"error\":" + JsonStr("Safety stop: " + uiSafetyReason) + "}"
                );
                return ERR_SAFETY_BLOCK;
            }
            var uiConfirmBtns = FindConfirmButtons(uia, root);
            string uiConfirmExcerpt;
            if (DetectConfirmCard(fullText, uiConfirmBtns, out uiConfirmExcerpt))
            {
                Console.WriteLine(
                    "{\"ok\":false,\"code\":" + ERR_NEEDS_APPROVAL +
                    ",\"needs_approval\":true,\"error\":\"Waiting for human approval on confirmation card.\"" +
                    ",\"confirm_buttons\":" + JsonStrArray(uiConfirmBtns) +
                    ",\"confirm_excerpt\":" + JsonStr(uiConfirmExcerpt) + "}"
                );
                return ERR_NEEDS_APPROVAL;
            }
            string reply = ExtractLatestAssistantReply(fullText);
            bool hasNewReply = !string.IsNullOrEmpty(reply) && !string.Equals(reply, prevReply, StringComparison.Ordinal);

            if (hasNewReply && TextEndsWithDone(reply))
            {
                // Instant return the moment DONE lands and stop button is gone!
                Console.WriteLine(
                    "{\"ok\":true,\"mode\":\"ui\",\"dispatch_ms\":" + dispatchMs +
                    ",\"total_ms\":" + totalSw.ElapsedMilliseconds +
                    ",\"foreground_unchanged\":" + (fgUnchanged ? "true" : "false") +
                    ",\"cloaked_after\":" + cloakedAfter +
                    ",\"result\":" + JsonStr(reply) + "}"
                );
                return 0;
            }

            if (hasNewReply && (sawBusy || totalSw.ElapsedMilliseconds - dispatchMs > 2500))
            {
                if (string.Equals(reply, lastReply, StringComparison.Ordinal))
                {
                    idleAfterReply++;
                    // Reply unchanged for 2 consecutive non-busy polls (~360ms) -> completed.
                    if (idleAfterReply >= 2)
                    {
                        Console.WriteLine(
                            "{\"ok\":true,\"mode\":\"ui\",\"dispatch_ms\":" + dispatchMs +
                            ",\"total_ms\":" + totalSw.ElapsedMilliseconds +
                            ",\"foreground_unchanged\":" + (fgUnchanged ? "true" : "false") +
                            ",\"cloaked_after\":" + cloakedAfter +
                            ",\"result\":" + JsonStr(reply) + "}"
                        );
                        return 0;
                    }
                }
                else
                {
                    lastReply = reply;
                    idleAfterReply = 0;
                }
            }

            Thread.Sleep(stepMs);
        }

        WriteJsonError(ERR_TIMEOUT, "Timed out waiting for completion after " + timeoutSec + "s");
        return ERR_TIMEOUT;
    }

    private static int CmdPollState()
    {
        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked) || minimized)
        {
            WriteJsonError(ERR_NO_WINDOW, "Gemini.exe unavailable or minimized.");
            return ERR_NO_WINDOW;
        }

        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);
        IUIAutomationElement stopBtn;
        List<string> confirmButtons;
        ScanButtonsOnce(uia, root, out stopBtn, out confirmButtons);
        var editNow = FindEditor(uia, root);
        string joined = ExtractAllVisibleText(uia, root, 16000);
        string reply = ExtractLatestAssistantReply(joined);
        string confirmExcerpt;
        bool hasConfirmCard = DetectConfirmCard(joined, confirmButtons, out confirmExcerpt);
        string safetyState; string safetyReason;
        DetectSafetyState(joined, editNow != null, out safetyState, out safetyReason);
        var chats = ListSidebarChatTitles(uia, root);
        string chatsTop = chats.Count > 0 ? chats[0] : "";

        Console.WriteLine(
            "{\"ok\":true,\"busy\":" + (stopBtn != null ? "true" : "false") +
            ",\"has_confirm_card\":" + (hasConfirmCard ? "true" : "false") +
            ",\"confirm_buttons\":" + JsonStrArray(confirmButtons) +
            ",\"confirm_excerpt\":" + JsonStr(confirmExcerpt) +
            ",\"safety_state\":" + JsonStr(safetyState) +
            ",\"safety_reason\":" + JsonStr(safetyReason) +
            ",\"chats_top\":" + JsonStr(chatsTop) +
            ",\"text_length\":" + joined.Length +
            ",\"reply\":" + JsonStr(reply) +
            ",\"text_tail\":" + JsonStr(joined.Length > 4000 ? joined.Substring(joined.Length - 4000) : joined) + "}"
        );
        return 0;
    }

    private static int CmdStop()
    {
        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked) || minimized)
        {
            WriteJsonError(ERR_NO_WINDOW, "Gemini.exe unavailable or minimized.");
            return ERR_NO_WINDOW;
        }

        IntPtr fgBefore = GetForegroundWindow();
        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);
        var stopBtn = FindButtonByNames(uia, root, StopBtnNames, true);
        if (stopBtn == null)
        {
            IntPtr fgAfterNone = GetForegroundWindow();
            Console.WriteLine("{\"ok\":true,\"had_stop_button\":false,\"stopped\":true,\"foreground_unchanged\":" + (fgBefore == fgAfterNone ? "true" : "false") + "}");
            return 0;
        }

        var inv = (IUIAutomationInvokePattern)stopBtn.GetCurrentPattern(UIA_PatternIds.UIA_InvokePatternId);
        inv.Invoke();

        bool stopped = false;
        for (int i = 0; i < 30; i++)
        {
            Thread.Sleep(100);
            if (FindButtonByNames(uia, root, StopBtnNames, true) == null)
            {
                stopped = true;
                break;
            }
        }
        IntPtr fgAfter = GetForegroundWindow();
        Console.WriteLine(
            "{\"ok\":true,\"had_stop_button\":true,\"stopped\":" + (stopped ? "true" : "false") +
            ",\"foreground_unchanged\":" + (fgBefore == fgAfter ? "true" : "false") + "}"
        );
        return 0;
    }

    private static int CmdClickConfirm(string buttonName)
    {
        string target = (buttonName ?? "").Trim();
        if (string.IsNullOrEmpty(target) || !ArrayContainsIgnoreCase(ConfirmAllowedButtons, target))
        {
            WriteJsonError(ERR_ARGS, "Button not in allowed confirmation whitelist: " + target);
            return ERR_ARGS;
        }

        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked) || minimized)
        {
            WriteJsonError(ERR_NO_WINDOW, "Gemini.exe unavailable or minimized.");
            return ERR_NO_WINDOW;
        }

        IntPtr fgBefore = GetForegroundWindow();
        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);
        var btn = FindButtonByNames(uia, root, new[] { target }, false);
        if (btn == null || btn.CurrentIsEnabled == 0)
        {
            WriteJsonError(ERR_INPUT_SUBMIT, "Confirmation button not found or disabled: " + target);
            return ERR_INPUT_SUBMIT;
        }

        var inv = (IUIAutomationInvokePattern)btn.GetCurrentPattern(UIA_PatternIds.UIA_InvokePatternId);
        inv.Invoke();
        Thread.Sleep(120);
        IntPtr fgAfter = GetForegroundWindow();
        Console.WriteLine(
            "{\"ok\":true,\"clicked\":" + JsonStr(SafeName(btn).Trim()) +
            ",\"foreground_unchanged\":" + (fgBefore == fgAfter ? "true" : "false") + "}"
        );
        return 0;
    }

    private static int CmdDump()
    {
        IntPtr hwnd; int pid; bool minimized; int cloaked;
        if (!TryFindGeminiWindow(out hwnd, out pid, out minimized, out cloaked))
        {
            WriteJsonError(ERR_NO_WINDOW, "Gemini.exe window not found.");
            return ERR_NO_WINDOW;
        }

        var uia = CreateUiaNoFocus();
        var root = GetRoot(uia, hwnd);
        var condBtn = uia.CreatePropertyCondition(UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_ControlTypeIds.UIA_ButtonControlTypeId);
        var btns = root.FindAll(TreeScope.TreeScope_Descendants, condBtn);

        var sb = new StringBuilder();
        sb.Append("{\"ok\":true,\"buttons\":[");
        if (btns != null)
        {
            for (int i = 0; i < btns.Length && i < 60; i++)
            {
                var b = btns.GetElement(i);
                if (i > 0) sb.Append(",");
                sb.Append("{\"name\":").Append(JsonStr(SafeName(b)))
                  .Append(",\"enabled\":").Append(b.CurrentIsEnabled != 0 ? "true" : "false")
                  .Append(",\"toggle\":").Append(JsonStr(GetToggleState(b)))
                  .Append("}");
            }
        }
        sb.Append("]}");
        Console.WriteLine(sb.ToString());
        return 0;
    }

    private static string SafeName(IUIAutomationElement el)
    {
        try { return el.CurrentName ?? ""; } catch { return ""; }
    }

    private static string SafeClass(IUIAutomationElement el)
    {
        try { return el.CurrentClassName ?? ""; } catch { return ""; }
    }

    private static string Truncate(string s, int max)
    {
        if (string.IsNullOrEmpty(s)) return "";
        return s.Length > max ? s.Substring(0, max) : s;
    }

    private static Dictionary<string, string> ParseOptions(string[] args, int start)
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        for (int i = start; i < args.Length; i++)
        {
            string a = args[i];
            if (!a.StartsWith("--")) continue;
            string key = a.Substring(2);
            if (key.StartsWith("no-", StringComparison.OrdinalIgnoreCase))
            {
                map[key.Substring(3)] = "false";
                continue;
            }
            if (i + 1 < args.Length && !args[i + 1].StartsWith("--"))
            {
                map[key] = args[++i];
            }
            else
            {
                map[key] = "true";
            }
        }
        return map;
    }

    private static string GetStr(Dictionary<string, string> opts, string key, string def)
    {
        string v;
        return opts.TryGetValue(key, out v) ? v : def;
    }

    private static bool GetBool(Dictionary<string, string> opts, string key, bool def)
    {
        string v;
        if (!opts.TryGetValue(key, out v)) return def;
        return v.Equals("true", StringComparison.OrdinalIgnoreCase) || v == "1";
    }

    private static double GetDouble(Dictionary<string, string> opts, string key, double def)
    {
        string v; double d;
        return (opts.TryGetValue(key, out v) && double.TryParse(v, out d)) ? d : def;
    }

    private static int GetInt(Dictionary<string, string> opts, string key, int def)
    {
        string v; int n;
        return (opts.TryGetValue(key, out v) && int.TryParse(v, out n)) ? n : def;
    }

    private static void WriteJsonError(int code, string message)
    {
        Console.WriteLine("{\"ok\":false,\"code\":" + code + ",\"error\":" + JsonStr(message) + "}");
    }

    private static string JsonStrArray(List<string> items)
    {
        var sb = new StringBuilder();
        sb.Append('[');
        if (items != null)
        {
            for (int i = 0; i < items.Count; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append(JsonStr(items[i]));
            }
        }
        sb.Append(']');
        return sb.ToString();
    }

    private static string JsonStr(string s)
    {
        if (s == null) return "\"\"";
        var sb = new StringBuilder(s.Length + 8);
        sb.Append('"');
        foreach (char c in s)
        {
            switch (c)
            {
                case '"': sb.Append("\\\""); break;
                case '\\': sb.Append("\\\\"); break;
                case '\b': sb.Append("\\b"); break;
                case '\f': sb.Append("\\f"); break;
                case '\n': sb.Append("\\n"); break;
                case '\r': sb.Append("\\r"); break;
                case '\t': sb.Append("\\t"); break;
                default:
                    if (c < 0x20 || c > 0x7e) sb.AppendFormat("\\u{0:x4}", (int)c);
                    else sb.Append(c);
                    break;
            }
        }
        sb.Append('"');
        return sb.ToString();
    }
}
