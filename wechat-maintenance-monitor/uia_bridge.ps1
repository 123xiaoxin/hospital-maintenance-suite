param([ValidateSet('status','capture')][string]$Action = 'status', [string]$ConfigPath)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @'
using System;
using System.Runtime.InteropServices;
public class MonitorNative {
 [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
 [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
 [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
}
'@
function FindId($root, [string]$id) {
 $condition = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty,$id)
 return $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants,$condition)
}
function CurrentTitle($root) {
 $id = 'content_view.top_content_view.title_h_view.left_v_view.left_content_v_view.left_ui_.big_title_line_h_view.current_chat_name_label'
 $label = FindId $root $id
 if ($null -eq $label) { return '' }
 return $label.Current.Name
}
$previous = [MonitorNative]::GetForegroundWindow()
$restored = $false
$wasMinimized = $false
$wechatHandle = [IntPtr]::Zero
try {
 $config = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
 if (@($config.groups).Count -eq 0) { throw '请先设置完整群名' }
 $proc = Get-Process Weixin,WeChat -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -match '微信|WeChat|Weixin' } | Select-Object -First 1
 if ($null -eq $proc) { throw '未找到已登录的微信主窗口' }
 $wechatHandle = $proc.MainWindowHandle
 $root = [System.Windows.Automation.AutomationElement]::FromHandle($wechatHandle)
 if ($Action -eq 'status') {
  $found = @()
  foreach ($group in $config.groups) {
   if ($null -ne (FindId $root ('session_item_' + $group))) { $found += $group }
  }
  @{ok=$true; version=$proc.MainModule.FileVersionInfo.FileVersion; available_groups=$found; current_is_target=(@($config.groups) -ccontains (CurrentTitle $root))} | ConvertTo-Json -Compress -Depth 6
  exit 0
 }
 $wasMinimized = [MonitorNative]::IsIconic($wechatHandle)
 [void][MonitorNative]::ShowWindow($wechatHandle,9)
 $restored = $true
 [void][MonitorNative]::SetForegroundWindow($wechatHandle)
 Start-Sleep -Milliseconds 350
 if ([MonitorNative]::GetForegroundWindow() -ne $wechatHandle) { throw '微信未能进入前台，本次取消读取' }
 $captures = @()
 foreach ($group in $config.groups) {
  $root = [System.Windows.Automation.AutomationElement]::FromHandle($wechatHandle)
  $session = FindId $root ('session_item_' + $group)
  if ($null -eq $session) {
   $captures += @{group=$group; error='会话列表中未找到完整群名，请将该群置顶并让它出现在列表中'; messages=@()}
   continue
  }
  $pattern = $null
  if (!$session.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern,[ref]$pattern)) { throw '当前微信版本不支持会话控件 Invoke，请停止并检查适配器' }
  ([System.Windows.Automation.InvokePattern]$pattern).Invoke()
  $matched = $false
  for ($attempt=0; $attempt -lt 12; $attempt++) {
   Start-Sleep -Milliseconds 150
   if ((CurrentTitle $root) -ceq $group) { $matched=$true; break }
  }
  if (!$matched -or [MonitorNative]::GetForegroundWindow() -ne $wechatHandle) { throw '聊天标题或前台窗口核对失败，本次取消读取' }
  $list = FindId $root 'chat_message_list'
  if ($null -eq $list) { throw '未找到消息列表，当前微信界面不兼容' }
  $items = $list.FindAll([System.Windows.Automation.TreeScope]::Children,[System.Windows.Automation.Condition]::TrueCondition)
  # 某些版本把消息控件放在 viewport 下，回退仅限消息列表内部。
  if (@($items | Where-Object { $_.Current.ClassName -match '^mmui::Chat.*ItemView$' }).Count -eq 0) {
   $items = $list.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)
  }
  $messages = @()
  foreach ($item in $items) {
   if ($item.Current.ClassName -notmatch '^mmui::Chat.*ItemView$') { continue }
   $rect = $item.Current.BoundingRectangle
   if ($item.Current.IsOffscreen -or $rect.IsEmpty -or $rect.Width -le 0 -or $rect.Height -le 0) { continue }
   $listRect = $list.Current.BoundingRectangle
   if ($rect.Bottom -le $listRect.Top -or $rect.Top -ge $listRect.Bottom) { continue }
   $raw = $item.Current.Name
   if (![string]::IsNullOrWhiteSpace($raw)) {
    $messages += @{raw=$raw; kind=$item.Current.ClassName; top=$rect.Top; left=$rect.Left}
   }
  }
  if ((CurrentTitle $root) -cne $group -or [MonitorNative]::GetForegroundWindow() -ne $wechatHandle) { throw '读取期间窗口或群名发生变化，丢弃本次结果' }
  $captures += @{group=$group; messages=@($messages | Sort-Object top,left)}
 }
 @{ok=$true; captures=$captures} | ConvertTo-Json -Compress -Depth 8
} catch {
 @{ok=$false; error=$_.Exception.Message} | ConvertTo-Json -Compress -Depth 4
 exit 1
} finally {
 if ($restored) {
  if ($wasMinimized) { [void][MonitorNative]::ShowWindow($wechatHandle,6) }
  if ($previous -ne [IntPtr]::Zero -and [MonitorNative]::GetForegroundWindow() -eq $wechatHandle) { [void][MonitorNative]::SetForegroundWindow($previous) }
 }
}
