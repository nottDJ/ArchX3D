"""
Generate the *variety* set: one known flat, drawn the many ways people draw.

``make_plans.py`` varies the building; this varies the drafter. Every case
holds the same 12 x 9 m five-room flat, so the expected storeys, rooms, doors
and windows are known exactly, and anything that comes out differently is the
drawing style defeating the engine: layers nobody named in English, walls as
hatches or multilines, floors on separate layout tabs, one plan standing for
nine storeys.

Written to ``tests/fixtures/variety/*.dxf`` with ``expected.json`` beside them::

    python tests/fixtures/make_variety.py
"""
import os
import ezdxf, math, sys
from ezdxf import units
from shapely.geometry import LineString, box, Polygon
from shapely.ops import unary_union
O=os.path.join(os.path.dirname(os.path.abspath(__file__)),'variety','')
def new(u=4,ver='R2010'):
    d=ezdxf.new(ver,setup=True)
    if ver!='R12': d.header['$INSUNITS']=u
    return d,d.modelspace()
# a flat: outer 12x9 m, walls centrelines (m), doors gaps, windows gaps
OUT=[((0,0),(12,0)),((12,0),(12,9)),((12,9),(0,9)),((0,9),(0,0))]
INN=[((0,4.5),(12,4.5)),((4,0),(4,4.5)),((8,0),(8,4.5)),((6,4.5),(6,9))]
DOORS=[((1.5,4.5),0.9,'h'),((5.5,4.5),0.9,'h'),((9.5,4.5),0.9,'h'),((6,6.5),0.9,'v'),((3,9),1.0,'h')]
WINS=[((2,0),1.5,'h'),((6,0),1.5,'h'),((10,0),1.5,'h'),((0,7),1.2,'v'),((12,7),1.2,'v')]
NAMES=[('BEDROOM 1',2,2.2),('BEDROOM 2',6,2.2),('KITCHEN',10,2.2),('LIVING',3,6.8),('DINING',9,6.8)]
def solid(out=OUT,inn=INN,to=.23,ti=.115,doors=DOORS,wins=WINS):
    w=unary_union([LineString(s).buffer(to/2,cap_style=3) for s in out]+[LineString(s).buffer(ti/2,cap_style=2) for s in inn])
    for (x,y),L,o in list(doors)+list(wins):
        w=w.difference(box(x-L/2,y-.2,x+L/2,y+.2) if o=='h' else box(x-.2,y-L/2,x+.2,y+L/2))
    return w
def rings(g):
    for p in (g.geoms if hasattr(g,'geoms') else [g]):
        yield list(p.exterior.coords)
        for i in p.interiors: yield list(i.coords)
def flat(m,k=1000,dx=0,dy=0,lw='WALL',ld='DOOR',lwn='WINDOW',lt='TEXT',mode='lines',names=NAMES,tf=lambda p:p,text=True):
    T=lambda x,y:tf(((x+dx)*k,(y+dy)*k))
    g=solid()
    for r in rings(g):
        pts=[T(*p) for p in r]
        if mode=='lines':
            for a,b in zip(pts,pts[1:]): m.add_line(a,b,dxfattribs={'layer':lw})
        elif mode=='poly': m.add_lwpolyline(pts,close=True,dxfattribs={'layer':lw})
    if mode=='hatch':
        for p in (g.geoms if hasattr(g,'geoms') else [g]):
            h=m.add_hatch(color=8,dxfattribs={'layer':lw}); h.paths.add_polyline_path([T(*q) for q in p.exterior.coords],is_closed=True)
            for i in p.interiors: h.paths.add_polyline_path([T(*q) for q in i.coords],is_closed=True,flags=16)
    if mode=='solid':
        for p in (g.geoms if hasattr(g,'geoms') else [g]):
            pass
    if mode in('width','single','mline'):
        for grp,t in((OUT,.23),(INN,.115)):
            for a,b in grp:
                L=math.dist(a,b); u=((b[0]-a[0])/L,(b[1]-a[1])/L); cuts=[]
                for (x,y),w,o in DOORS+WINS:
                    s=(x-a[0])*u[0]+(y-a[1])*u[1]; off=abs(-(x-a[0])*u[1]+(y-a[1])*u[0])
                    if off<.01 and 0<s<L and (o=='h')==(abs(u[0])>.5): cuts.append((s-w/2,s+w/2))
                cuts.sort(); s0=0
                for c in cuts+[(L,L)]:
                    if c[0]>s0:
                        p,q=[T(a[0]+u[0]*s,a[1]+u[1]*s) for s in(s0,c[0])]
                        if mode=='width': m.add_lwpolyline([p,q],dxfattribs={'layer':lw,'const_width':t*k})
                        elif mode=='single': m.add_line(p,q,dxfattribs={'layer':lw})
                        else:
                            m.add_mline([p,q],close=False,dxfattribs={'layer':lw,'scale_factor':t*k,'justification':1})
                    s0=c[1]
    for (x,y),w,o in DOORS:
        hx,hy=(x-w/2,y) if o=='h' else (x,y-w/2)
        e=(hx,hy+w) if o=='h' else (hx+w,hy)
        m.add_line(T(hx,hy),T(*e),dxfattribs={'layer':ld})
        c=T(hx,hy); a0=math.degrees(math.atan2(T(hx+1,hy)[1]-c[1],T(hx+1,hy)[0]-c[0]))
        m.add_arc(c,w*k,a0,a0+90,dxfattribs={'layer':ld})
    for (x,y),w,o in WINS:
        for off in(-.115,0,.115):
            p,q=((x-w/2,y+off),(x+w/2,y+off)) if o=='h' else ((x+off,y-w/2),(x+off,y+w/2))
            m.add_line(T(*p),T(*q),dxfattribs={'layer':lwn})
    if text:
        for n,x,y in names: m.add_text(n,height=.2*k,dxfattribs={'layer':lt}).set_placement(T(x-1,y))
exp={}
def save(doc_,n,**e): doc_.saveas(O+n+'.dxf'); exp[n]=e
F=dict(b=1,l=1,r=5,d=5,w=5)
d,m=new(); flat(m); save(d,'01_plain_mm',**F)
d,m=new(); flat(m,lw='0',ld='0',lwn='0',lt='0'); save(d,'02_all_layer0',**F)
d,m=new(); flat(m,lw='A1',ld='B2',lwn='C3',lt='D4'); save(d,'03_meaningless_layers',**F)
d,m=new(); flat(m,lw='墙体',ld='门窗',lwn='门窗',lt='文字'); save(d,'04_chinese',**F)
d,m=new(); flat(m,lw='PAREDES',ld='PUERTAS',lwn='VENTANAS',lt='TEXTOS',names=[('DORMITORIO 1',2,2.2),('DORMITORIO 2',6,2.2),('COCINA',10,2.2),('SALA',3,6.8),('COMEDOR',9,6.8)]); save(d,'05_spanish',**F)
d,m=new(); flat(m,lw='Wände',ld='Türen',lwn='Fenster'); save(d,'06_german',**F)
d,m=new(); flat(m,lw='СТЕНЫ',ld='ДВЕРИ',lwn='ОКНА'); save(d,'07_russian',**F)
d,m=new(); flat(m,mode='poly'); save(d,'08_closed_polys',**F)
d,m=new(); flat(m,mode='hatch'); save(d,'09_hatch_only',**F)
d,m=new(); flat(m,mode='width'); save(d,'10_wide_polylines',**F)
d,m=new(); flat(m,mode='mline'); save(d,'11_mline',**F)
d,m=new(); flat(m,mode='single'); save(d,'12_single_line',**F)
a=math.radians(27); R=lambda p:(p[0]*math.cos(a)-p[1]*math.sin(a)+5e5,p[0]*math.sin(a)+p[1]*math.cos(a)+3e6)
d,m=new(); flat(m,tf=R); save(d,'13_rotated_far',**F)
d,m=new(ver='R12'); flat(m); save(d,'14_r12',**F)
d,m=new(0); flat(m,k=39.37); save(d,'15_unitless_inch',**F)
d,m=new(6); flat(m,k=1); save(d,'16_metres',**F)
d,m=new(5); flat(m,k=100); save(d,'17_cm',**F)
d,m=new(); b=d.blocks.new('PLAN'); flat(b); m.add_blockref('PLAN',(1000,1000),dxfattribs={'xscale':-1}); save(d,'18_mirrored_block',**F)
# floors
def titled(n,titles,mode='row',names=None,**kw):
    d,m=new()
    for i,t in enumerate(titles):
        dx,dy=(i%4*20,-(i//4)*18)
        flat(m,dx=dx,dy=dy,**kw); m.add_text(t,height=450,dxfattribs={'layer':'TEXT'}).set_placement(((dx+2)*1000,(dy-3)*1000))
    return d
save(titled('',['GROUND FLOOR PLAN','FIRST FLOOR PLAN','SECOND FLOOR PLAN','THIRD FLOOR PLAN','FOURTH FLOOR PLAN']),'20_g4',b=1,l=5,r=25,d=25,w=25)
save(titled('',['GROUND FLOOR PLAN','TYPICAL FLOOR PLAN (1ST TO 9TH FLOOR)','TERRACE FLOOR PLAN']),'21_typical_1to9',b=1,l=11,r=55,d=55,w=55)
save(titled('',['STILT FLOOR PLAN','TYPICAL 2ND, 4TH, 6TH FLOOR PLAN','TYPICAL 1ST, 3RD, 5TH FLOOR PLAN']),'22_typical_oddeven',b=1,l=7,r=35,d=35,w=35)
save(titled('',['PLANTA BAJA','PLANTA PRIMERA','PLANTA SEGUNDA']),'23_spanish_floors',b=1,l=3,r=15,d=15,w=15)
save(titled('',['ERDGESCHOSS','1. OBERGESCHOSS','2. OBERGESCHOSS']),'24_german_floors',b=1,l=3,r=15,d=15,w=15)
save(titled('',['REZ-DE-CHAUSSÉE','1ER ÉTAGE','2ÈME ÉTAGE']),'25_french_floors',b=1,l=3,r=15,d=15,w=15)
save(titled('',['LEVEL 1','LEVEL 2','LEVEL 3']),'26_level_n',b=1,l=3,r=15,d=15,w=15)
save(titled('',['G.F. PLAN','F.F. PLAN','S.F. PLAN']),'27_abbrev',b=1,l=3,r=15,d=15,w=15)
save(titled('',['BASEMENT FLOOR PLAN','GROUND FLOOR PLAN','MEZZANINE FLOOR PLAN','FIRST FLOOR PLAN','PENTHOUSE FLOOR PLAN']),'28_basement_mezz',b=1,l=5,r=25,d=25,w=25)
# paper layouts only, one floor each
d,_=new()
for i,t in enumerate(['Ground Floor','First Floor']):
    L=d.layouts.new(t); flat(L)
save(d,'29_paperspace_floors',b=1,l=2,r=10,d=10,w=10)
# big apartment: 6x2 flats sharing walls with corridor
d,m=new()
for j,yy in enumerate((0,11)):
    for i in range(6):
        flat(m,dx=i*12,dy=yy) if j else flat(m,dx=i*12,dy=yy,tf=lambda p:p)
for x0,x1 in((0,72000),):
    pass
m.add_line((-115,9115),(-115,10885),dxfattribs={'layer':'WALL'});m.add_line((115,9115),(115,10885),dxfattribs={'layer':'WALL'})
m.add_line((71885,9115),(71885,10885),dxfattribs={'layer':'WALL'});m.add_line((72115,9115),(72115,10885),dxfattribs={'layer':'WALL'})
# ten windows fall on a party wall shared by two flats and are drawn twice there
save(d,'30_twelve_flats',b=1,l=1,r=61,d=60,w=50)
import json; json.dump(exp,open(O+'expected.json','w'),indent=1)
