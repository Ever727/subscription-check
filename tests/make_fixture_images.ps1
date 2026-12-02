# Optional Windows-only generator for synthetic, shareable acceptance screenshots.
# App runtime and automated tests require no imaging packages.
Add-Type -AssemblyName System.Drawing
$fixtureDirectory = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../docs/acceptance/images'))
[System.IO.Directory]::CreateDirectory($fixtureDirectory) | Out-Null
$fixtureCases = @(
    @{ Name = '01-active'; Service = '示例视频'; Channel = '官网'; State = '自动续费已开启'; Detail = '下次扣费前至少24小时关闭自动续费。' },
    @{ Name = '02-closed'; Service = '示例视频'; Channel = '官网'; State = '自动续费已关闭'; Detail = '关闭后本期会员权益继续有效。' },
    @{ Name = '03-processing'; Service = '示例视频'; Channel = '官网'; State = '关闭申请处理中'; Detail = '此页面尚未显示关闭成功。' },
    @{ Name = '04-home-only'; Service = '示例视频'; Channel = '官网'; State = '欢迎来到会员首页'; Detail = '本页未显示续费状态。' },
    @{ Name = '05-other-channel'; Service = '示例视频'; Channel = 'App Store'; State = '自动续费已关闭'; Detail = '本页属于另一购买渠道，请分开核对。' },
    @{ Name = '06-benefits-end'; Service = '示例音乐'; Channel = '官网'; State = '自动续费已关闭'; Detail = '取消后本期会员权益立即终止。' },
    @{ Name = '07-obligation'; Service = '示例视频'; Channel = '官网'; State = '自动续费已关闭'; Detail = '关闭后仍需支付剩余2个月费用，共50元。' }
)
$fixtureTitleFont = [System.Drawing.Font]::new('Microsoft YaHei', 26)
$fixtureBodyFont = [System.Drawing.Font]::new('Microsoft YaHei', 18)
$fixtureSmallFont = [System.Drawing.Font]::new('Microsoft YaHei', 14)
$fixtureInk = [System.Drawing.SolidBrush]::new([System.Drawing.Color]::FromArgb(25,42,35))
$fixtureBrand = [System.Drawing.SolidBrush]::new([System.Drawing.Color]::FromArgb(23,84,68))
try {
    foreach ($fixtureCase in $fixtureCases) {
        $fixtureBitmap = [System.Drawing.Bitmap]::new(1000, 720)
        $fixtureGraphics = [System.Drawing.Graphics]::FromImage($fixtureBitmap)
        try {
            $fixtureGraphics.Clear([System.Drawing.Color]::FromArgb(243,245,239))
            $fixtureGraphics.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
            $fixtureGraphics.DrawString('模拟材料 · 不是真实账户或平台页面', $fixtureSmallFont, $fixtureBrand, 40, 25)
            $fixtureGraphics.DrawString($fixtureCase.Service + ' · 订阅管理', $fixtureTitleFont, $fixtureInk, 40, 80)
            $fixtureGraphics.FillRectangle([System.Drawing.Brushes]::White, 30, 160, 940, 490)
            $fixtureGraphics.DrawString('账号：SYNTHETIC-USER（演示遮盖区域）', $fixtureBodyFont, $fixtureInk, 55, 185)
            $fixtureGraphics.DrawString('购买渠道：' + $fixtureCase.Channel, $fixtureBodyFont, $fixtureInk, 55, 245)
            $fixtureGraphics.DrawString('套餐：连续包月', $fixtureBodyFont, $fixtureInk, 55, 295)
            $fixtureGraphics.DrawString($fixtureCase.State, $fixtureTitleFont, $fixtureBrand, 55, 365)
            $fixtureGraphics.DrawString($fixtureCase.Detail, $fixtureBodyFont, $fixtureInk, 55, 435)
            if ($fixtureCase.Name -ne '04-home-only' -and $fixtureCase.Name -ne '06-benefits-end') {
                $fixtureGraphics.DrawString('会员权益有效期至2026年12月31日。', $fixtureBodyFont, $fixtureInk, 55, 505)
            }
            $fixtureGraphics.DrawString('页面时间：2026年11月26日 10:30', $fixtureSmallFont, $fixtureInk, 55, 580)
            $fixtureGraphics.DrawString('验收用途：检查识别、引用、未知项及多轮核对；不代表实际模型表现。', $fixtureSmallFont, $fixtureInk, 40, 670)
            $fixtureBitmap.Save((Join-Path $fixtureDirectory ($fixtureCase.Name + '.png')), [System.Drawing.Imaging.ImageFormat]::Png)
        } finally { $fixtureGraphics.Dispose(); $fixtureBitmap.Dispose() }
    }
} finally { $fixtureTitleFont.Dispose(); $fixtureBodyFont.Dispose(); $fixtureSmallFont.Dispose(); $fixtureInk.Dispose(); $fixtureBrand.Dispose() }
Write-Output ('Created ' + $fixtureCases.Count + ' synthetic fixture images in ' + $fixtureDirectory)
