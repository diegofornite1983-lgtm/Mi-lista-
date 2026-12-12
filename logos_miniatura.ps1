param([Parameter(Mandatory=$true)][string]$Entrada,[Parameter(Mandatory=$true)][string]$Salida)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @'
using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices;
using System.Globalization;
public static class MiniaturaElcano {
    const int Width=256, Height=144, Inset=6;
    static readonly double[] Levels = LuminanceLevels();
    static double[] LuminanceLevels() {
        var levels=new double[256];
        for(int i=0;i<256;i++){
            double c=i/255d;
            levels[i]=c<=0.04045 ? c/12.92 : Math.Pow((c+0.055)/1.055,2.4);
        }
        return levels;
    }
    static Bitmap Canvas(int width,int height) {
        return new Bitmap(width,height,PixelFormat.Format32bppArgb);
    }
    static void Resize(Graphics g, Image image, Rectangle destination, Rectangle source) {
        g.InterpolationMode=InterpolationMode.HighQualityBicubic;
        g.PixelOffsetMode=PixelOffsetMode.HighQuality;
        using(var attributes=new ImageAttributes()) {
            attributes.SetWrapMode(WrapMode.TileFlipXY);
            g.DrawImage(image,destination,source.X,source.Y,source.Width,source.Height,GraphicsUnit.Pixel,attributes);
        }
    }
    static int Distance(byte[] pixels,int offset, Color color) {
        return Math.Abs(pixels[offset+2]-color.R)+Math.Abs(pixels[offset+1]-color.G)+Math.Abs(pixels[offset]-color.B);
    }
    public static string Render(string input,string output) {
        string original=MeasureAndDraw(input,output);
        for(int pass=0; pass<2; pass++){
            string[] measured=MeasureAndDraw(output,null).Split(',');
            double fill=Math.Max(int.Parse(measured[2])/(double)Width,int.Parse(measured[3])/(double)Height);
            if(fill>=0.86) break;
            string temp=output+".ajuste";
            try {
                MeasureAndDraw(output,temp);
                File.Replace(temp,output,null);
            } finally {if(File.Exists(temp)) File.Delete(temp);}
        }
        return original;
    }
    static string MeasureAndDraw(string input,string output) {
        using(var stream=File.OpenRead(input))
        using(var img=Image.FromStream(stream,true,true)) {
            int w=img.Width, h=img.Height;
            if(w<12 || h<8 || w>10000 || h>10000 || (long)w*h>16000000) throw new Exception("dimensiones");
            double factor=Math.Min(1,384d/Math.Max(w,h));
            int sw=Math.Max(1,(int)Math.Round(w*factor)), sh=Math.Max(1,(int)Math.Round(h*factor));
            using(var sample=Canvas(sw,sh)) {
                using(var g=Graphics.FromImage(sample)){
                    g.CompositingMode=CompositingMode.SourceCopy;
                    Resize(g,img,new Rectangle(0,0,sw,sh),new Rectangle(0,0,w,h));
                }
                byte[] pix=new byte[sw*sh*4];
                var bits=sample.LockBits(new Rectangle(0,0,sw,sh),ImageLockMode.ReadOnly,PixelFormat.Format32bppArgb);
                try {for(int row=0; row<sh; row++) Marshal.Copy(IntPtr.Add(bits.Scan0,row*bits.Stride),pix,row*sw*4,sw*4);}
                finally {sample.UnlockBits(bits);}
                int edge=0, clear=0;
                Color bg=Color.FromArgb(pix[2],pix[1],pix[0]);
                int matches=0;
                for(int y=0;y<sh;y++) for(int x=0;x<sw;x++){
                    if(x>0 && x<sw-1 && y>0 && y<sh-1) continue;
                    int i=(y*sw+x)*4;
                    edge++;
                    if(pix[i+3]<28) clear++;
                    if(pix[i+3]>245 && Distance(pix,i,bg)<40) matches++;
                }
                bool alpha=clear>=edge/3, uniform=!alpha && matches>=edge*0.94;
                int left=sw, top=sh, right=-1, bottom=-1, count=0, light=0, veryDark=0;
                for(int y=0;y<sh;y++) for(int x=0;x<sw;x++){
                    int i=(y*sw+x)*4;
                    if(alpha && pix[i+3]<26 || uniform && Distance(pix,i,bg)<43) continue;
                    left=Math.Min(left,x); top=Math.Min(top,y);right=Math.Max(right,x);bottom=Math.Max(bottom,y);
                    if(pix[i+3]>=128){
                        count++;
                        double lum=Levels[pix[i]]*0.0722+Levels[pix[i+1]]*0.7152+Levels[pix[i+2]]*0.2126;
                        if(lum>0.18) light++;
                        if(lum<0.035) veryDark++;
                    }
                }
                if(count<12 || right<left || bottom<top) throw new Exception("sin dibujo acreditable");
                int lx=Math.Max(0,(int)Math.Floor((left-1d)*w/sw)), ty=Math.Max(0,(int)Math.Floor((top-1d)*h/sh));
                int rx=Math.Min(w,(int)Math.Ceiling((right+2d)*w/sw)), by=Math.Min(h,(int)Math.Ceiling((bottom+2d)*h/sh));
                var crop=Rectangle.FromLTRB(lx,ty,rx,by);
                if(crop.Width<12 || crop.Height<8) throw new Exception("dibujo insuficiente");
                double fit=Math.Min((Width-2d*Inset)/crop.Width,(Height-2d*Inset)/crop.Height);
                int dw=(int)Math.Round(crop.Width*fit), dh=(int)Math.Round(crop.Height*fit);
                if(dw<6 || dh<6) throw new Exception("proporcion extrema");
                if(output!=null) using(var dest=new Bitmap(Width,Height,PixelFormat.Format24bppRgb)){
                    using(var g=Graphics.FromImage(dest)){
                        g.Clear(uniform ? bg : light>=count*0.57 && veryDark<count*0.10 ? Color.FromArgb(21,24,30) : Color.FromArgb(244,246,249));
                        Resize(g,img,new Rectangle((Width-dw)/2,(Height-dh)/2,dw,dh),crop);
                    }
                    dest.Save(output,ImageFormat.Png);
                }
                return String.Format(CultureInfo.InvariantCulture,"{0},{1},{2},{3},{4},{5},{6},{7}",
                    w,h,right-left+1,bottom-top+1,sw,sh,dw,dh);
            }
        }
    }
}
'@
function Convertir-VectorVerificado([string]$src,[string]$png) {
    Add-Type -AssemblyName WindowsBase,PresentationCore
    $cfg=New-Object System.Xml.XmlReaderSettings
    $cfg.DtdProcessing=[System.Xml.DtdProcessing]::Prohibit
    $cfg.XmlResolver=$null
    $cfg.MaxCharactersInDocument=32000
    $lector=[System.Xml.XmlReader]::Create($src,$cfg)
    try {
        $xml=New-Object System.Xml.XmlDocument
        $xml.XmlResolver=$null
        $xml.Load($lector)
    } finally { $lector.Dispose() }
    $svg=$xml.DocumentElement
    if($svg.LocalName -ne 'svg' -or $svg.NamespaceURI -ne 'http://www.w3.org/2000/svg'){throw 'Vector no admitido'}
    $nodes=@($svg.SelectNodes('.//*'))
    if($nodes.Count -gt 40 -or @($nodes | Where-Object {
        $_.LocalName -notin 'g','path','defs','clipPath','rect' -or $_.HasAttribute('transform')
    }).Count){throw 'Composición vectorial no admitida'}
    $box=$svg.GetAttribute('viewBox') -split '\s+'
    if($box.Count -ne 4 -or $box[0] -ne '0' -or $box[1] -ne '0'){throw 'Encuadre no admitido'}
    $ci=[Globalization.CultureInfo]::InvariantCulture
    $w=[Double]::Parse($box[2],$ci); $h=[Double]::Parse($box[3],$ci)
    if($w -lt 15 -or $h -lt 12 -or $w -gt 512 -or $h -gt 512){throw 'Dimensiones no admitidas'}
    $f=[Math]::Min(4,512/[Math]::Max($w,$h))
    $visual=New-Object System.Windows.Media.DrawingVisual
    $dc=$visual.RenderOpen()
    try {
        $dc.PushTransform((New-Object System.Windows.Media.ScaleTransform($f,$f)))
        $clip=$svg.SelectSingleNode(".//*[local-name()='clipPath']/*[local-name()='rect']")
        if($clip){
            $cw=[Double]::Parse($clip.GetAttribute('width'),$ci)
            $ch=[Double]::Parse($clip.GetAttribute('height'),$ci)
            $dc.PushClip((New-Object System.Windows.Media.RectangleGeometry((New-Object System.Windows.Rect(0,0,$cw,$ch)))))
        }
        foreach($path in $svg.SelectNodes(".//*[local-name()='path']")){
            $d=$path.GetAttribute('d')
            if($path.GetAttribute('fill') -ne 'white' -or $d.Length -gt 24000){throw 'Trazado no admitido'}
            $dc.DrawGeometry([System.Windows.Media.Brushes]::White,$null,[System.Windows.Media.Geometry]::Parse($d))
        }
        if($clip){$dc.Pop()}
        $dc.Pop()
    } finally {$dc.Close()}
    $result=New-Object System.Windows.Media.Imaging.RenderTargetBitmap([int][Math]::Ceiling($w*$f),[int][Math]::Ceiling($h*$f),96,96,[System.Windows.Media.PixelFormats]::Pbgra32)
    $result.Render($visual)
    $encoder=New-Object System.Windows.Media.Imaging.PngBitmapEncoder
    $encoder.Frames.Add([System.Windows.Media.Imaging.BitmapFrame]::Create($result))
    $out=[IO.File]::Open($png,[IO.FileMode]::CreateNew)
    try {$encoder.Save($out)} finally {$out.Dispose()}
}

foreach ($archivo in Get-ChildItem -LiteralPath $Entrada -File) {
    try {
        $dest = Join-Path $Salida ($archivo.BaseName + '.png')
        $fuente=$archivo.FullName
        if($archivo.Extension -eq '.vector'){
            $fuente=Join-Path $Salida ($archivo.BaseName + '-vector.png')
            Convertir-VectorVerificado $archivo.FullName $fuente
        }
        $medida = [MiniaturaElcano]::Render($fuente,$dest)
        [Console]::WriteLine(('{0},{1}' -f $archivo.BaseName,$medida))
    } catch {
        [Console]::WriteLine(('{0},omitido' -f $archivo.BaseName))
    }
}
