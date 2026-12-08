param(
    [int]$AppPid,
    [string]$Label,
    [int]$Seconds,
    [switch]$Radio
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$pidProperty = [System.Windows.Automation.AutomationElement]::ProcessIdProperty
$controlProperty = [System.Windows.Automation.AutomationElement]::ControlTypeProperty
$windowCondition = [System.Windows.Automation.PropertyCondition]::new($pidProperty, $AppPid)
$controlType = if ($Radio) { [System.Windows.Automation.ControlType]::RadioButton } else {
    [System.Windows.Automation.ControlType]::Button
}
$condition = [System.Windows.Automation.PropertyCondition]::new($controlProperty, $controlType)
$clock = [System.Diagnostics.Stopwatch]::StartNew()
while ($clock.Elapsed.TotalSeconds -lt $Seconds -and (Get-Process -Id $AppPid -ErrorAction SilentlyContinue)) {
    foreach ($window in $root.FindAll([System.Windows.Automation.TreeScope]::Children, $windowCondition)) {
        try {
            foreach ($control in $window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)) {
                $current = $control.Current
                if (-not $current.IsEnabled -or $current.IsOffscreen) { continue }
                if ($Radio -and $current.Name.StartsWith($Label, [StringComparison]::Ordinal)) {
                    $control.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
                    exit 0
                }
                if (-not $Radio -and $current.Name -ceq $Label) {
                    $control.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                    exit 0
                }
            }
        } catch [System.Windows.Automation.ElementNotAvailableException] {
            # WebView2 replaces the accessibility nodes as the page changes.
        }
    }
    Start-Sleep -Seconds 1
}
throw "Could not activate setup control '$Label' in app process $AppPid"
