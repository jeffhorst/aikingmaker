"""Render original shaded relief for the known Greenbelt. Build-time dependencies only."""
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import map_coordinates

rng = np.random.default_rng(177)
size = 3
h,w = 960*size,540*size
y,x = np.indices((h,w),dtype=np.float32)/size
x-=270
y-=105

def noise(radius):
    grid = rng.normal(size=(int(960/radius)+4,int(540/radius)+4)).astype('f')
    return map_coordinates(grid,[y/radius+106/radius+1,x/radius+271/radius+1],order=3)

def sat(a):
    return np.clip(a,0,1)

def mix(base,overlay,t):
    return base+(np.asarray(overlay)-base)*t[...,None]

broad,medium,fine,detail = (noise(r) for r in (55,19,6,1.4))
forest = sat((49-(x+110)*.78-abs(y-197)*.59+broad*16+medium*11+fine*5)/10)
hill = sat((y-327+medium*16+broad*20)/70)
paper = rng.normal(0,1,x.shape).astype('f')
ground = mix(np.array([194,192,126]),[191,161,93],hill)
ground = mix(ground,[61,96,57],forest)
ground += (broad*10+medium*6+fine*5+detail*3+paper*4)[...,None]

# Overlapping ridges, lit from the northwest.
z = np.zeros_like(x)
for _ in range(290):
    u,v=rng.uniform(-270,270),rng.uniform(315,855)
    a,b=rng.uniform(11,34),rng.uniform(6,17)
    i,j=int((u+270)*size),int((v+105)*size)
    sl=np.s_[max(0,j-150):j+150,max(0,i-240):i+240]
    dx=x[sl]-u
    dy=y[sl]-v+dx*rng.uniform(-.6,.6)+fine[sl]*.5
    z[sl]+=rng.uniform(6,16)*np.exp(-((dx/a)**2+(dy/b)**2)*1.3)
z = (z+fine*1.1+detail*.35)*hill+medium*1.4
gy,gx=np.gradient(z)
shade=np.tanh((gx+gy*1.3)*size*.8)
ground+=(shade*49)[...,None]

# Broken tree canopy with clusters of individual crowns and cast shadows.
img=Image.fromarray(np.clip(ground,0,255).astype('uint8'))
d=ImageDraw.Draw(img,'RGBA')
for j in range(0,h,6):
    for i in range(0,w,7):
        if rng.random() > forest[j,i]*.95+.008:continue
        u,v=i+rng.uniform(-5,5),j+rng.uniform(-4,4)
        r=rng.uniform(5,13)
        k=int(rng.normal(0,13)+medium[j,i]*9)
        d.ellipse((u-r,v-r*.45,u+r*1.25,v+r*.95),fill=(26,42,30,155))
        d.ellipse((u-r,v-r,u+r*.73,v+r*.52),fill=(64+k,98+k,53+k,230))
        d.ellipse((u-r*.92,v-r,u+r*.25,v-r*.03),fill=(118+k,143+k,70+k,205))
        d.arc((u-r,v-r,u+r*.4,v+r*.4),190,285,fill=(211,203,126,160),width=2)
img.save(Path(__file__).with_name('relief.jpg'),quality=91,optimize=True)
