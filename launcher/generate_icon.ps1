param(
    [string]$OutputPath = (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "app.ico")
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing

function New-RoundedRectPath {
    param(
        [float]$X,
        [float]$Y,
        [float]$Width,
        [float]$Height,
        [float]$Radius
    )
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = $Radius * 2.0
    $path.AddArc($X, $Y, $d, $d, 180, 90)
    $path.AddArc($X + $Width - $d, $Y, $d, $d, 270, 90)
    $path.AddArc($X + $Width - $d, $Y + $Height - $d, $d, $d, 0, 90)
    $path.AddArc($X, $Y + $Height - $d, $d, $d, 90, 90)
    $path.CloseFigure()
    return $path
}

function Render-IconPngBytes {
    param([int]$Size)

    $bmp = New-Object System.Drawing.Bitmap($Size, $Size, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    try {
        $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
        $g.Clear([System.Drawing.Color]::Transparent)

        $s = [float]$Size
        $pad = [math]::Max(0.5, $s * 0.04)
        $tileSize = $s - ($pad * 2.0)
        $radius = $s * 0.22

        $bgColor = [System.Drawing.ColorTranslator]::FromHtml("#0c0f14")
        $borderColor = [System.Drawing.ColorTranslator]::FromHtml("#252f3f")
        $cyanColor = [System.Drawing.ColorTranslator]::FromHtml("#38bdf8")
        $greenColor = [System.Drawing.ColorTranslator]::FromHtml("#22c55e")
        $haloColor = [System.Drawing.Color]::FromArgb(72, $greenColor.R, $greenColor.G, $greenColor.B)

        $rectPath = New-RoundedRectPath -X $pad -Y $pad -Width $tileSize -Height $tileSize -Radius $radius
        $bgBrush = New-Object System.Drawing.SolidBrush($bgColor)
        try {
            $g.FillPath($bgBrush, $rectPath)
        } finally {
            $bgBrush.Dispose()
        }

        $borderWidth = [math]::Max(1.0, $s * 0.045)
        $borderPen = New-Object System.Drawing.Pen($borderColor, $borderWidth)
        try {
            $g.DrawPath($borderPen, $rectPath)
        } finally {
            $borderPen.Dispose()
            $rectPath.Dispose()
        }

        # Downward price-drop sparkline descending toward bottom-right
        $points = New-Object 'System.Drawing.PointF[]' 4
        $points[0] = New-Object System.Drawing.PointF(($s * 0.20), ($s * 0.31))
        $points[1] = New-Object System.Drawing.PointF(($s * 0.42), ($s * 0.50))
        $points[2] = New-Object System.Drawing.PointF(($s * 0.56), ($s * 0.39))
        $points[3] = New-Object System.Drawing.PointF(($s * 0.75), ($s * 0.69))

        $lineWidth = [math]::Max(1.6, $s * 0.095)
        $linePen = New-Object System.Drawing.Pen($cyanColor, $lineWidth)
        $linePen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
        $linePen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
        $linePen.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round
        try {
            $g.DrawLines($linePen, $points)
        } finally {
            $linePen.Dispose()
        }

        $dotCenter = $points[3]
        if ($Size -ge 48) {
            $haloRadius = $s * 0.175
            $haloBrush = New-Object System.Drawing.SolidBrush($haloColor)
            try {
                $g.FillEllipse(
                    $haloBrush,
                    $dotCenter.X - $haloRadius,
                    $dotCenter.Y - $haloRadius,
                    $haloRadius * 2.0,
                    $haloRadius * 2.0
                )
            } finally {
                $haloBrush.Dispose()
            }
        }

        $dotRadius = [math]::Max(1.6, $s * 0.105)
        $dotBrush = New-Object System.Drawing.SolidBrush($greenColor)
        try {
            $g.FillEllipse(
                $dotBrush,
                $dotCenter.X - $dotRadius,
                $dotCenter.Y - $dotRadius,
                $dotRadius * 2.0,
                $dotRadius * 2.0
            )
        } finally {
            $dotBrush.Dispose()
        }

        $ms = New-Object System.IO.MemoryStream
        try {
            $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
            return ,$ms.ToArray()
        } finally {
            $ms.Dispose()
        }
    } finally {
        $g.Dispose()
        $bmp.Dispose()
    }
}

$sizes = @(16, 32, 48, 256)
$images = New-Object System.Collections.Generic.List[byte[]]
foreach ($sz in $sizes) {
    $bytes = Render-IconPngBytes -Size $sz
    $images.Add($bytes)
}

$outDir = Split-Path -Parent $OutputPath
if (-not (Test-Path $outDir)) {
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null
}

$fs = [System.IO.File]::Open($OutputPath, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write)
$bw = New-Object System.IO.BinaryWriter($fs)
try {
    # ICO header (6 bytes): reserved(2), type=1(2), count(2)
    $bw.Write([uint16]0)
    $bw.Write([uint16]1)
    $bw.Write([uint16]$sizes.Count)

    $offset = 6 + (16 * $sizes.Count)
    for ($i = 0; $i -lt $sizes.Count; $i++) {
        $sz = $sizes[$i]
        $pngBytes = $images[$i]
        $dimByte = if ($sz -ge 256) { [byte]0 } else { [byte]$sz }

        $bw.Write($dimByte)                 # width
        $bw.Write($dimByte)                 # height
        $bw.Write([byte]0)                  # color palette count
        $bw.Write([byte]0)                  # reserved
        $bw.Write([uint16]1)                # color planes
        $bw.Write([uint16]32)               # bits per pixel
        $bw.Write([uint32]$pngBytes.Length) # image byte length
        $bw.Write([uint32]$offset)          # offset from start of file

        $offset += $pngBytes.Length
    }

    foreach ($pngBytes in $images) {
        $bw.Write($pngBytes)
    }
} finally {
    $bw.Dispose()
    $fs.Dispose()
}

$fileInfo = Get-Item $OutputPath
Write-Host ("Icono generado: {0} ({1} bytes, tamanos: {2})" -f $fileInfo.FullName, $fileInfo.Length, ($sizes -join ", "))
