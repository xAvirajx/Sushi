<#
.SYNOPSIS
    Visual inspection, Win32 window inspection, UI Automation tree dump,
    and RAM/CPU telemetry harness for Project Sushi auditing on Windows.

.PARAMETER Mode
    FullScreen | Window | UIATree | Telemetry

.PARAMETER OutPath
    Output PNG path (required for FullScreen and Window modes).

.PARAMETER TitlePattern
    Case-insensitive .NET regex matched against top-level window titles
    (used by Window and UIATree modes).

.PARAMETER ProcessPattern
    Case-insensitive .NET regex matched against process names without extension
    or executable name (used by Telemetry mode).

.PARAMETER MaxDepth
    Maximum recursion depth for UIATree (default: 12).

.PARAMETER MaxNodes
    Maximum total elements returned by UIATree (default: 500).

.PARAMETER BudgetMB
    Target RAM budget in MiB for Telemetry comparison (default: 800).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("FullScreen", "Window", "UIATree", "Telemetry")]
    [string]$Mode,

    [string]$OutPath = "",
    [string]$TitlePattern = "",
    [string]$ProcessPattern = "",
    [int]$MaxDepth = 12,
    [int]$MaxNodes = 500,
    [double]$BudgetMB = 800.0
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Ensure UTF-8 console output for clean JSON piping
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms

if (-not ([System.Management.Automation.PSTypeName]"SushiEyesNative.Win32").Type) {
    $csharp = @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

namespace SushiEyesNative
{
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT
    {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
        public int Width { get { return Right - Left; } }
        public int Height { get { return Bottom - Top; } }
    }

    public class WindowInfo
    {
        public long Hwnd;
        public string Title;
        public string ClassName;
        public uint ProcessId;
        public RECT WindowRect;
        public RECT ExtendedFrameBounds;
        public bool HasExtendedFrameBounds;
        public long ExStyle;
        public long Style;
        public bool IsTopMost;
        public bool IsTransparent;
        public bool IsLayered;
        public bool IsToolWindow;
        public bool IsNoActivate;
        public bool IsVisible;
    }

    public static class Win32
    {
        public const int GWL_STYLE = -16;
        public const int GWL_EXSTYLE = -20;

        public const long WS_EX_TOPMOST = 0x00000008L;
        public const long WS_EX_TRANSPARENT = 0x00000020L;
        public const long WS_EX_TOOLWINDOW = 0x00000080L;
        public const long WS_EX_LAYERED = 0x00080000L;
        public const long WS_EX_NOACTIVATE = 0x08000000L;

        public const int DWMWA_EXTENDED_FRAME_BOUNDS = 9;

        private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern bool IsWindowVisible(IntPtr hWnd);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

        [DllImport("user32.dll")]
        private static extern int GetWindowTextLength(IntPtr hWnd);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

        [DllImport("user32.dll")]
        private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

        [DllImport("user32.dll")]
        private static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

        [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")]
        private static extern IntPtr GetWindowLongPtr64(IntPtr hWnd, int nIndex);

        [DllImport("user32.dll", EntryPoint = "GetWindowLongW")]
        private static extern int GetWindowLong32(IntPtr hWnd, int nIndex);

        [DllImport("dwmapi.dll")]
        private static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out RECT pvAttribute, int cbAttribute);

        [DllImport("user32.dll")]
        private static extern bool SetProcessDpiAwarenessContext(IntPtr value);

        [DllImport("shcore.dll")]
        private static extern int SetProcessDpiAwareness(int awareness);

        [DllImport("user32.dll")]
        private static extern bool SetProcessDPIAware();

        public static string EnableDpiAwareness()
        {
            // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
            try
            {
                if (SetProcessDpiAwarenessContext(new IntPtr(-4)))
                {
                    return "PerMonitorAwareV2";
                }
            }
            catch (EntryPointNotFoundException) { }
            catch (DllNotFoundException) { }

            // PROCESS_PER_MONITOR_DPI_AWARE = 2
            try
            {
                int hr = SetProcessDpiAwareness(2);
                if (hr == 0)
                {
                    return "PerMonitorAware";
                }
                // E_ACCESSDENIED (0x80070005) means awareness is already set by host process
                if (hr == unchecked((int)0x80070005))
                {
                    return "AlreadySetByHost";
                }
            }
            catch (EntryPointNotFoundException) { }
            catch (DllNotFoundException) { }

            try
            {
                if (SetProcessDPIAware())
                {
                    return "SystemAware";
                }
            }
            catch (EntryPointNotFoundException) { }

            return "DefaultOrAlreadySet";
        }

        private static long GetWindowLongCompat(IntPtr hWnd, int nIndex)
        {
            if (IntPtr.Size == 8)
            {
                return GetWindowLongPtr64(hWnd, nIndex).ToInt64();
            }
            return GetWindowLong32(hWnd, nIndex);
        }

        public static List<WindowInfo> GetTopLevelWindows()
        {
            List<WindowInfo> results = new List<WindowInfo>();
            EnumWindows(delegate(IntPtr hWnd, IntPtr lParam)
            {
                bool visible = IsWindowVisible(hWnd);
                int titleLen = GetWindowTextLength(hWnd);
                StringBuilder titleSb = new StringBuilder(Math.Max(titleLen + 2, 2));
                GetWindowText(hWnd, titleSb, titleSb.Capacity);

                StringBuilder classSb = new StringBuilder(256);
                GetClassName(hWnd, classSb, classSb.Capacity);

                uint pid = 0;
                GetWindowThreadProcessId(hWnd, out pid);

                RECT rect;
                GetWindowRect(hWnd, out rect);

                RECT extRect;
                bool hasExt = false;
                try
                {
                    hasExt = (DwmGetWindowAttribute(hWnd, DWMWA_EXTENDED_FRAME_BOUNDS, out extRect, Marshal.SizeOf(typeof(RECT))) == 0);
                }
                catch
                {
                    extRect = rect;
                    hasExt = false;
                }

                long exStyle = GetWindowLongCompat(hWnd, GWL_EXSTYLE);
                long style = GetWindowLongCompat(hWnd, GWL_STYLE);

                WindowInfo info = new WindowInfo
                {
                    Hwnd = hWnd.ToInt64(),
                    Title = titleSb.ToString(),
                    ClassName = classSb.ToString(),
                    ProcessId = pid,
                    WindowRect = rect,
                    ExtendedFrameBounds = extRect,
                    HasExtendedFrameBounds = hasExt,
                    ExStyle = exStyle,
                    Style = style,
                    IsTopMost = (exStyle & WS_EX_TOPMOST) != 0,
                    IsTransparent = (exStyle & WS_EX_TRANSPARENT) != 0,
                    IsLayered = (exStyle & WS_EX_LAYERED) != 0,
                    IsToolWindow = (exStyle & WS_EX_TOOLWINDOW) != 0,
                    IsNoActivate = (exStyle & WS_EX_NOACTIVATE) != 0,
                    IsVisible = visible
                };
                results.Add(info);
                return true;
            }, IntPtr.Zero);
            return results;
        }
    }
}
"@
    Add-Type -TypeDefinition $csharp -Language CSharp
}

function Save-ScreenRegion {
    param(
        [int]$Left,
        [int]$Top,
        [int]$Width,
        [int]$Height,
        [string]$DestinationPath
    )
    if ($Width -le 0 -or $Height -le 0) {
        throw "Invalid capture dimensions: ${Width}x${Height}"
    }

    $fullPath = [System.IO.Path]::GetFullPath($DestinationPath)
    $parentDir = [System.IO.Path]::GetDirectoryName($fullPath)
    if ($parentDir -and -not (Test-Path -LiteralPath $parentDir)) {
        New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
    }

    $bitmap = New-Object System.Drawing.Bitmap($Width, $Height, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    try {
        # CopyFromScreen rejects combined flags on CopyPixelOperation in .NET;
        # SourceCopy captures DWM-composited Direct2D/layered/topmost windows on Win10/11.
        $graphics.CopyFromScreen($Left, $Top, 0, 0, (New-Object System.Drawing.Size($Width, $Height)), [System.Drawing.CopyPixelOperation]::SourceCopy)
        $bitmap.Save($fullPath, [System.Drawing.Imaging.ImageFormat]::Png)
    }
    finally {
        $graphics.Dispose()
        $bitmap.Dispose()
    }
    return $fullPath
}

function Get-MatchingWindows {
    param([string]$Pattern)
    $regex = New-Object System.Text.RegularExpressions.Regex($Pattern, [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    $all = [SushiEyesNative.Win32]::GetTopLevelWindows()
    $matchesList = New-Object System.Collections.Generic.List[object]
    foreach ($win in $all) {
        if (-not $win.IsVisible) { continue }
        if ($win.WindowRect.Width -le 0 -or $win.WindowRect.Height -le 0) { continue }
        if (-not $regex.IsMatch($win.Title)) { continue }

        $procName = ""
        try {
            $proc = Get-Process -Id $win.ProcessId -ErrorAction Stop
            $procName = $proc.ProcessName
        }
        catch {
            $procName = "unknown"
        }

        $boundsObj = [ordered]@{
            left   = $win.WindowRect.Left
            top    = $win.WindowRect.Top
            width  = $win.WindowRect.Width
            height = $win.WindowRect.Height
        }
        $extObj = $null
        if ($win.HasExtendedFrameBounds) {
            $extObj = [ordered]@{
                left   = $win.ExtendedFrameBounds.Left
                top    = $win.ExtendedFrameBounds.Top
                width  = $win.ExtendedFrameBounds.Width
                height = $win.ExtendedFrameBounds.Height
            }
        }

        $winEntry = [ordered]@{
            hwnd                  = ("0x{0:X}" -f $win.Hwnd)
            hwnd_decimal          = $win.Hwnd
            title                 = $win.Title
            class_name            = $win.ClassName
            process_id            = $win.ProcessId
            process_name          = $procName
            bounds                = $boundsObj
            extended_frame_bounds = $extObj
            ex_style_hex          = ("0x{0:X8}" -f $win.ExStyle)
            style_hex             = ("0x{0:X8}" -f $win.Style)
            top_most              = $win.IsTopMost
            ws_ex_topmost         = $win.IsTopMost
            ws_ex_transparent     = $win.IsTransparent
            ws_ex_layered         = $win.IsLayered
            ws_ex_toolwindow      = $win.IsToolWindow
            ws_ex_noactivate      = $win.IsNoActivate
        }
        $matchesList.Add($winEntry)
    }
    return $matchesList
}

function Convert-UiaElement {
    param(
        [System.Windows.Automation.AutomationElement]$Element,
        [System.Windows.Automation.TreeWalker]$Walker,
        [int]$Depth,
        [int]$MaxDepthLimit,
        [ref]$NodeCounter,
        [int]$MaxNodesLimit
    )
    if ($null -eq $Element) { return $null }
    if ($NodeCounter.Value -ge $MaxNodesLimit) { return $null }
    $NodeCounter.Value++

    $node = [ordered]@{}
    try {
        $ct = $Element.Current.ControlType
        $rect = $Element.Current.BoundingRectangle
        $rectObj = $null
        if (-not $rect.IsEmpty -and -not [double]::IsInfinity($rect.Left) -and -not [double]::IsInfinity($rect.Width)) {
            $rectObj = [ordered]@{
                left   = [math]::Round($rect.Left, 1)
                top    = [math]::Round($rect.Top, 1)
                width  = [math]::Round($rect.Width, 1)
                height = [math]::Round($rect.Height, 1)
            }
        }

        $node["control_type"] = if ($null -ne $ct) { $ct.ProgrammaticName } else { "" }
        $node["name"] = $Element.Current.Name
        $node["automation_id"] = $Element.Current.AutomationId
        $node["is_keyboard_focusable"] = [bool]$Element.Current.IsKeyboardFocusable
        $node["is_offscreen"] = [bool]$Element.Current.IsOffscreen
        $node["bounding_rectangle"] = $rectObj
    }
    catch {
        $node["error"] = $_.Exception.Message
        return $node
    }

    $children = New-Object System.Collections.Generic.List[object]
    if ($Depth -lt $MaxDepthLimit -and $NodeCounter.Value -lt $MaxNodesLimit) {
        try {
            $child = $Walker.GetFirstChild($Element)
            while ($null -ne $child -and $NodeCounter.Value -lt $MaxNodesLimit) {
                $childNode = Convert-UiaElement -Element $child -Walker $Walker -Depth ($Depth + 1) -MaxDepthLimit $MaxDepthLimit -NodeCounter $NodeCounter -MaxNodesLimit $MaxNodesLimit
                if ($null -ne $childNode) {
                    $children.Add($childNode)
                }
                $child = $Walker.GetNextSibling($child)
            }
        }
        catch {
            $node["children_error"] = $_.Exception.Message
        }
    }
    $node["children"] = $children.ToArray()
    return $node
}

$dpiMode = [SushiEyesNative.Win32]::EnableDpiAwareness()
$timestamp = (Get-Date).ToUniversalTime().ToString("o")

switch ($Mode) {
    "FullScreen" {
        if ([string]::IsNullOrWhiteSpace($OutPath)) {
            throw "-OutPath is required for -Mode FullScreen"
        }
        $vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
        $savedPath = Save-ScreenRegion -Left $vs.Left -Top $vs.Top -Width $vs.Width -Height $vs.Height -DestinationPath $OutPath
        $fileInfo = Get-Item -LiteralPath $savedPath
        $screenList = New-Object System.Collections.Generic.List[object]
        foreach ($scr in [System.Windows.Forms.Screen]::AllScreens) {
            $screenObj = [ordered]@{
                device_name = $scr.DeviceName
                primary     = $scr.Primary
                left        = $scr.Bounds.Left
                top         = $scr.Bounds.Top
                width       = $scr.Bounds.Width
                height      = $scr.Bounds.Height
            }
            $screenList.Add($screenObj)
        }

        $vsObj = [ordered]@{
            left   = $vs.Left
            top    = $vs.Top
            width  = $vs.Width
            height = $vs.Height
        }
        $result = [ordered]@{
            mode           = "FullScreen"
            timestamp_utc  = $timestamp
            dpi_awareness  = $dpiMode
            out_path       = $savedPath
            bytes          = $fileInfo.Length
            virtual_screen = $vsObj
            monitors       = $screenList.ToArray()
        }
        $result | ConvertTo-Json -Depth 6
    }

    "Window" {
        if ([string]::IsNullOrWhiteSpace($TitlePattern)) {
            throw "-TitlePattern is required for -Mode Window"
        }
        if ([string]::IsNullOrWhiteSpace($OutPath)) {
            throw "-OutPath is required for -Mode Window"
        }

        $vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
        $matched = Get-MatchingWindows -Pattern $TitlePattern
        $captured = New-Object System.Collections.Generic.List[object]

        $baseFull = [System.IO.Path]::GetFullPath($OutPath)
        $baseDir = [System.IO.Path]::GetDirectoryName($baseFull)
        $baseName = [System.IO.Path]::GetFileNameWithoutExtension($baseFull)
        $baseExt = [System.IO.Path]::GetExtension($baseFull)
        if ([string]::IsNullOrWhiteSpace($baseExt)) { $baseExt = ".png" }

        $idx = 0
        foreach ($win in $matched) {
            $idx++
            $targetPath = if ($idx -eq 1) {
                $baseFull
            } else {
                [System.IO.Path]::Combine($baseDir, "${baseName}_${idx}${baseExt}")
            }

            $x1 = [math]::Max($win.bounds.left, $vs.Left)
            $y1 = [math]::Max($win.bounds.top, $vs.Top)
            $x2 = [math]::Min($win.bounds.left + $win.bounds.width, $vs.Left + $vs.Width)
            $y2 = [math]::Min($win.bounds.top + $win.bounds.height, $vs.Top + $vs.Height)
            $cw = $x2 - $x1
            $ch = $y2 - $y1

            $entry = [ordered]@{}
            foreach ($k in $win.Keys) { $entry[$k] = $win[$k] }

            if ($cw -gt 0 -and $ch -gt 0) {
                $savedPath = Save-ScreenRegion -Left $x1 -Top $y1 -Width $cw -Height $ch -DestinationPath $targetPath
                $capRegion = [ordered]@{
                    left   = $x1
                    top    = $y1
                    width  = $cw
                    height = $ch
                }
                $entry["out_path"] = $savedPath
                $entry["captured_region"] = $capRegion
                $entry["bytes"] = (Get-Item -LiteralPath $savedPath).Length
            }
            else {
                $entry["out_path"] = $null
                $entry["capture_error"] = "Window bounds lie completely outside virtual screen"
            }
            $captured.Add($entry)
        }

        $capturedArr = $captured.ToArray()
        $result = [ordered]@{
            mode          = "Window"
            timestamp_utc = $timestamp
            dpi_awareness = $dpiMode
            title_pattern = $TitlePattern
            match_count   = $captured.Count
            windows       = $capturedArr
        }
        $result | ConvertTo-Json -Depth 8
    }

    "UIATree" {
        if ([string]::IsNullOrWhiteSpace($TitlePattern)) {
            throw "-TitlePattern is required for -Mode UIATree"
        }

        Add-Type -AssemblyName UIAutomationClient
        Add-Type -AssemblyName UIAutomationTypes

        $matched = Get-MatchingWindows -Pattern $TitlePattern
        $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
        $trees = New-Object System.Collections.Generic.List[object]

        foreach ($win in $matched) {
            $nodeCounter = 0
            $rootElem = $null
            $rootError = $null
            try {
                $rootElem = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$win.hwnd_decimal)
            }
            catch {
                $rootError = $_.Exception.Message
            }

            $treeData = if ($null -ne $rootElem) {
                Convert-UiaElement -Element $rootElem -Walker $walker -Depth 0 -MaxDepthLimit $MaxDepth -NodeCounter ([ref]$nodeCounter) -MaxNodesLimit $MaxNodes
            } else {
                $null
            }

            $treeEntry = [ordered]@{
                window     = $win
                node_count = $nodeCounter
                truncated  = ($nodeCounter -ge $MaxNodes)
                error      = $rootError
                uia_tree   = $treeData
            }
            $trees.Add($treeEntry)
        }

        $treesArr = $trees.ToArray()
        $result = [ordered]@{
            mode          = "UIATree"
            timestamp_utc = $timestamp
            dpi_awareness = $dpiMode
            title_pattern = $TitlePattern
            match_count   = $trees.Count
            max_depth     = $MaxDepth
            max_nodes     = $MaxNodes
            windows       = $treesArr
        }
        $result | ConvertTo-Json -Depth 25
    }

    "Telemetry" {
        if ([string]::IsNullOrWhiteSpace($ProcessPattern)) {
            throw "-ProcessPattern is required for -Mode Telemetry"
        }

        $regex = New-Object System.Text.RegularExpressions.Regex($ProcessPattern, [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
        $cimProcs = @(Get-CimInstance -ClassName Win32_Process)

        $childrenByParent = @{}
        $cimByPid = @{}
        foreach ($cp in $cimProcs) {
            $procId = [int]$cp.ProcessId
            $ppid = [int]$cp.ParentProcessId
            $cimByPid[$procId] = $cp
            if (-not $childrenByParent.ContainsKey($ppid)) {
                $childrenByParent[$ppid] = New-Object System.Collections.Generic.List[int]
            }
            $childrenByParent[$ppid].Add($procId)
        }

        $rootPids = New-Object System.Collections.Generic.HashSet[int]
        foreach ($cp in $cimProcs) {
            $exeName = [string]$cp.Name
            $stemName = [System.IO.Path]::GetFileNameWithoutExtension($exeName)
            if ($regex.IsMatch($exeName) -or $regex.IsMatch($stemName)) {
                [void]$rootPids.Add([int]$cp.ProcessId)
            }
        }

        # Breadth-first expansion to collect full process tree without duplicates
        $treePids = New-Object System.Collections.Generic.HashSet[int]
        $queue = New-Object System.Collections.Generic.Queue[int]
        foreach ($rpid in $rootPids) {
            if ($treePids.Add($rpid)) {
                $queue.Enqueue($rpid)
            }
        }
        while ($queue.Count -gt 0) {
            $current = $queue.Dequeue()
            if ($childrenByParent.ContainsKey($current)) {
                foreach ($childPid in $childrenByParent[$current]) {
                    if ($cimByPid.ContainsKey($childPid) -and $treePids.Add($childPid)) {
                        $queue.Enqueue($childPid)
                    }
                }
            }
        }

        $procRows = New-Object System.Collections.Generic.List[object]
        [double]$totalWsMb = 0.0
        [double]$totalPrivMb = 0.0
        [double]$totalCpuSec = 0.0
        [int]$totalThreads = 0
        [int]$totalHandles = 0

        [double]$rootWsMb = 0.0
        [double]$rootPrivMb = 0.0
        [double]$rootCpuSec = 0.0
        [int]$rootThreads = 0
        [int]$rootHandles = 0

        foreach ($procId in ($treePids | Sort-Object)) {
            $cp = $cimByPid[$procId]
            $isRoot = $rootPids.Contains($procId)
            $wsMb = 0.0
            $privMb = 0.0
            $cpuSec = 0.0
            $threads = 0
            $handles = 0
            $procName = [System.IO.Path]::GetFileNameWithoutExtension([string]$cp.Name)
            $statError = $null

            try {
                $gp = Get-Process -Id $procId -ErrorAction Stop
                $procName = $gp.ProcessName
                $wsMb = [math]::Round($gp.WorkingSet64 / 1MB, 2)
                $privMb = [math]::Round($gp.PrivateMemorySize64 / 1MB, 2)
                $threads = $gp.Threads.Count
                $handles = $gp.HandleCount
                try {
                    $cpuSec = [math]::Round($gp.TotalProcessorTime.TotalSeconds, 3)
                }
                catch {
                    $cpuSec = 0.0
                }
            }
            catch {
                $statError = $_.Exception.Message
            }

            $totalWsMb += $wsMb
            $totalPrivMb += $privMb
            $totalCpuSec += $cpuSec
            $totalThreads += $threads
            $totalHandles += $handles

            if ($isRoot) {
                $rootWsMb += $wsMb
                $rootPrivMb += $privMb
                $rootCpuSec += $cpuSec
                $rootThreads += $threads
                $rootHandles += $handles
            }

            $row = [ordered]@{
                pid                 = $procId
                parent_pid          = [int]$cp.ParentProcessId
                name                = $procName
                exe                 = [string]$cp.Name
                is_root_match       = $isRoot
                is_child_descendant = (-not $isRoot)
                working_set_mb      = $wsMb
                private_memory_mb   = $privMb
                cpu_time_seconds    = $cpuSec
                thread_count        = $threads
                handle_count        = $handles
            }
            if ($statError) {
                $row["stat_error"] = $statError
            }
            $procRows.Add($row)
        }

        $totalWsRounded = [math]::Round($totalWsMb, 2)
        $matchedRootsTotals = [ordered]@{
            working_set_mb    = [math]::Round($rootWsMb, 2)
            private_memory_mb = [math]::Round($rootPrivMb, 2)
            cpu_time_seconds  = [math]::Round($rootCpuSec, 3)
            thread_count      = $rootThreads
            handle_count      = $rootHandles
        }
        $treeTotals = [ordered]@{
            working_set_mb    = $totalWsRounded
            private_memory_mb = [math]::Round($totalPrivMb, 2)
            cpu_time_seconds  = [math]::Round($totalCpuSec, 3)
            thread_count      = $totalThreads
            handle_count      = $totalHandles
        }
        $procArray = $procRows.ToArray()
        $result = [ordered]@{
            mode                 = "Telemetry"
            timestamp_utc        = $timestamp
            process_pattern      = $ProcessPattern
            budget_mb            = $BudgetMB
            within_budget        = ($totalWsRounded -le $BudgetMB)
            headroom_mb          = [math]::Round($BudgetMB - $totalWsRounded, 2)
            matched_root_count   = $rootPids.Count
            tree_process_count   = $procRows.Count
            matched_roots_totals = $matchedRootsTotals
            tree_totals          = $treeTotals
            processes            = $procArray
        }
        $result | ConvertTo-Json -Depth 6
    }
}
