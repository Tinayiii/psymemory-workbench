/* Interactive prototype. Relationships come from the explicitly selected demo dataset. */
(() => {
  'use strict';
  const model = window.networkReferenceModel,content = window.networkReferenceContent;
  let nodes=model.nodes,edges=model.edges,byId=model.byId;
  let drawnById=byId;
  const {width:W,height:H} = model;
  const NS = 'http://www.w3.org/2000/svg',MIN_ZOOM=.45,MAX_ZOOM=6;
  const $ = selector => document.querySelector(selector);
  const svg=$('#network'),world=$('#world'),stage=$('#stage'),drawer=$('#detail-drawer'),tooltip=$('#node-tooltip');
  const liveLayout=model.graphCatalog&&window.graphViewportLayout;
  let sceneKey='',sceneCatalog=null,replacingScene=false,compactScene=false;
  if(liveLayout)stage.classList.add('graph-density');
  const camera={x:0,y:0,k:1},graphics=new Map(),hits=new Map(),labels=new Map(),lines=new Map(),visible=new Set(),layerVisible=new Set();
  const haloLimits=new Map();
  let haloScale=0;
  const motionBudget=nodes.length>300?12:32;
  let movingNodes=[],movingEdges=[],visibleEdges=[],shownLabels=new Set();
  let selected=null,hovered=null,roving=model.events[0]?.id||nodes[0]?.id||null,lastPoint=null,gesture=null,pinch=null,moved=false;
  const motionAPI=window.networkReferenceMotion,reducedMotion=matchMedia('(prefers-reduced-motion: reduce)');
  const motions=new Map(nodes.map(node=>{const state=motionAPI.create(node);if(!reducedMotion.matches)motionAPI.sample(state);return [node.id,state];}));
  // Large live graphs expand each event into many SVG elements. Keep motion
  // opt-in above this conservative budget; navigation and selection stay live.
  let motionPaused=Boolean(window.dshLiveWorkbench&&nodes.length>300),animationFrame=0,lastFrameTime=null,canvasPointer=null,keyboardNode=null;
  const pointers=new Map();
  const clamp=(value,min,max)=>Math.max(min,Math.min(max,value));
  const esc=text=>String(text ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const el=(tag,attrs={})=>{const item=document.createElementNS(NS,tag);Object.entries(attrs).forEach(([k,v])=>item.setAttribute(k,v));return item;};
  const attr=(item,key,value)=>{value=String(value);if(item.getAttribute(key)!==value)item.setAttribute(key,value);};
  const style=(item,key,value)=>{value=String(value);if(item.style[key]!==value)item.style[key]=value;};
  const pending=node=>node.status==='pending'||node.evidenceReviewStatus==='needs_review';
  const reviewLabel=node=>node.evidenceReviewStatus==='needs_review'?'证据待核对':'待复核';
  const caption=node=>node.level==='l3' ? `L3 ${node.typeName}` : node.level==='l2' ? `L2 ${node.typeName}` : node.level==='l1' ? `L1 ${node.typeName}` : node.level==='schema' ? '图式分类' : node.level==='event' ? 'L1 事件' : `事件要素 · ${node.typeName}`;
  const inlineElementKinds=new Set(['emotion','body','thought','behavior','meaning']);
  function graphTitle(node){
    if(liveLayout&&node.graphTier===4&&inlineElementKinds.has(node.kind)&&node.value){
      return node.title+' · '+node.value;
    }
    return node.title;
  }
  const nodeName=node=>`${caption(node)}：${graphTitle(node)}${pending(node)?`（${reviewLabel(node)}）`:''}`;
  const layer=()=>camera.k<.9?'overview':camera.k<1.85?'relations':'detail';
  const size=node=>node.radius/Math.sqrt(camera.k);
  const viewPoint=event=>new DOMPoint(event.clientX,event.clientY).matrixTransform(svg.getScreenCTM().inverse());
  const screenScale=()=>{const m=svg.getScreenCTM();return Math.hypot(m.a,m.b);};
  const positionFor=node=>{
    const point=drawnById.get(node.id),state=motions.get(node.id),factor=1/Math.sqrt(camera.k);
    return {x:point.x+state.x*factor,y:point.y+state.y*factor};
  };
  const screenPoint=(node,base=false,matrix=svg.getScreenCTM())=>{const point=base?node:positionFor(node);return new DOMPoint(camera.x+point.x*camera.k,camera.y+point.y*camera.k).matrixTransform(matrix);};
  const focusedEvent=()=>selected?.level==='event'?selected:byId.get(selected?.parentId);
  const focusTarget=()=>focusedEvent()||selected;
  const activeContext=()=>model.contextFor((liveLayout?focusTarget():selected)||hovered);
  // Independent SVG surfaces keep a moving endpoint from invalidating the
  // raster for thousands of static elements. Hit targets stay in the accessible
  // main SVG; pointer picking already uses the sampled node coordinates.
  function motionSurface(id,before=false) {
    const surface=el('svg',{id,viewBox:`0 0 ${W} ${H}`,preserveAspectRatio:svg.getAttribute('preserveAspectRatio'),'aria-hidden':'true'});
    surface.style.cssText='position:absolute;inset:0;width:100%;height:var(--graph-svg-height,100%);pointer-events:none;contain:paint;will-change:transform;z-index:0';
    svg.style.position='relative';svg.style.zIndex='0';
    svg.insertAdjacentElement(before?'beforebegin':'afterend',surface);
    const group=el('g');surface.append(group);return group;
  }
  const motionLinks=motionSurface('motion-links',true),motionGraphics=motionSurface('motion-graphics');
  motionLinks.classList.add('links');
  const motionNodeLayer=el('g'),motionLabels=el('g');
  motionGraphics.append(motionNodeLayer,motionLabels,$('#node-highlights'));

  Object.entries(model.colors).forEach(([kind,color])=>{
    const gradient=el('radialGradient',{id:`halo-${kind}`});
    gradient.append(el('stop',{offset:'0%','stop-color':color,'stop-opacity':.78}),el('stop',{offset:'32%','stop-color':color,'stop-opacity':.38}),el('stop',{offset:'66%','stop-color':color,'stop-opacity':.09}),el('stop',{offset:'100%','stop-color':color,'stop-opacity':0}));
    $('#graph-defs').append(gradient);
    const pearl=el('radialGradient',{id:'pearl-'+kind,cx:'39%',cy:'34%',r:'80%'});
    const halo=el('radialGradient',{id:'soft-halo-'+kind});
    for(const [offset,mix] of [['0%',76],['55%',41],['100%',8]]){
      pearl.append(el('stop',{offset,'stop-color':`color-mix(in srgb, #f8f7f3 ${mix}%, ${color})`}));
    }
    for(const [offset,tint,opacity] of [['0%','#f4f2ee',.82],['34%','#ebeae6',.4],['61%',color,.2],['100%',color,0]]){
      halo.append(el('stop',{offset,'stop-color':tint,'stop-opacity':opacity}));
    }
    $('#graph-defs').append(pearl,halo);
  });
  const surface=el('radialGradient',{id:'sphere-surface',cx:'43%',cy:'40%',r:'88%',fx:'40%',fy:'37%'});
  [['0%','#ffffff'],['32%','#f5f6f7'],['70%','#e9edf0'],['100%','#cdd4db']].forEach(([offset,color])=>surface.append(el('stop',{offset,'stop-color':color})));
  const gleam=el('radialGradient',{id:'sphere-gleam'});
  gleam.append(el('stop',{offset:'0%','stop-color':'#fff','stop-opacity':.14}),el('stop',{offset:'100%','stop-color':'#fff','stop-opacity':0}));
  $('#graph-defs').append(surface,gleam);
  function createGraphElements(){
  edges.forEach(edge=>{
    const a=drawnById.get(edge.a),b=drawnById.get(edge.b);
    const line=el('line',{x1:a.x,y1:a.y,x2:b.x,y2:b.y,'data-edge':edge.id,'data-kind':edge.kind,'data-pending':edge.pending,'data-review-status':edge.reviewStatus||'current'});
    if(edge.reviewStatus==='needs_review')line.setAttribute('stroke-dasharray','3 3');
    if(edge.statusLabel){const title=el('title');title.textContent=edge.statusLabel;line.append(title);}
    $('#links').append(line);lines.set(edge.id,line);
  });
  nodes.forEach(node=>{
    const group=el('g',{class:'graph-node','data-node':node.id,'data-level':node.level,'data-kind':node.kind,'data-status':node.status});
    if(node.graphTier)group.dataset.tier=node.graphTier;
    if(compactScene)group.style.setProperty('--node-color',node.color);
    const halo=el('circle',{class:'graph-halo',cx:node.x,cy:node.y,fill:`url(#${compactScene?'soft-halo':'halo'}-${node.kind})`});
    const material=el('g',{class:'sphere-surface',opacity:.8});
    const body=el('circle',{cx:node.x,cy:node.y,r:node.radius,fill:compactScene?`url(#pearl-${node.kind})`:'url(#sphere-surface)'});
    const glint=el('ellipse',{cx:node.x-node.radius*.27,cy:node.y-node.radius*.32,rx:node.radius*.37,ry:node.radius*.22,fill:'url(#sphere-gleam)'}),rim=el('circle',{class:'sphere-edge',cx:node.x,cy:node.y,r:node.radius});
    material.append(body,glint,rim);
    const ring=el('circle',{class:'status-ring',cx:node.x,cy:node.y,stroke:node.color});
    group.append(halo,material,ring);let image=null;
    if(node.kind==='attachment') {image=photoSVG(node);Object.entries({x:node.x-12,y:node.y-12,width:24,height:24}).forEach(([key,value])=>image.setAttribute(key,value));group.append(image);}
    $('#graph-nodes').append(group);graphics.set(node.id,{group,halo,body,material,glint,rim,ring,image});
    const motion=motions.get(node.id);group.dataset.breathPeriod=motion.breathPeriod.toFixed(3);group.dataset.floatPeriod=motion.floatPeriod.toFixed(3);
    const label=el('text',{class:'graph-label','data-level':node.level,'data-label-for':node.id});
    if(node.graphTier)label.dataset.tier=node.graphTier;
    label.style.display='none';
    label.textContent=(node.title.length>19?node.title.slice(0,18)+'…':node.title)+(pending(node)?` · ${reviewLabel(node)}`:'');
    const captionGroup=el('g');
    if(liveLayout){
      const guide=el('polyline',{class:'graph-label-leader','aria-hidden':'true','data-label-leader-for':node.id});
      guide.style.display='none';
      captionGroup.append(guide);
    }
    captionGroup.append(label);
    $('#graph-labels').append(captionGroup);labels.set(node.id,label);
    const hit=el('g',{class:'node-hit',role:'button',tabindex:node.id===roving?0:-1,'aria-label':nodeName(node),'data-node-id':node.id});
    hit.append(el('circle',{class:'hit-area',cx:node.x,cy:node.y}));
    $('#node-hits').append(hit);hits.set(node.id,hit);
    hit.addEventListener('focus',()=>{keyboardNode=node;setHovered(node,screenPoint(node));});
    hit.addEventListener('blur',()=>{keyboardNode=null;if(!replacingScene&&!pointers.size){setHovered(canvasPointer?pick(viewPoint(canvasPointer)):null);}});
  });
  }

  function mountScene(nextNodes,nextEdges){
    replacingScene=true;
    nodes=nextNodes;edges=nextEdges;drawnById=new Map(nodes.map(node=>[node.id,node]));
    for(const surface of [$('#links'),$('#graph-nodes'),$('#graph-labels'),$('#node-hits'),motionLinks,motionNodeLayer,motionLabels,$('#node-highlights')])surface.replaceChildren();
    for(const map of [graphics,hits,labels,lines])map.clear();
    haloScale=0;
    shownLabels.clear();
    for(const id of motions.keys())if(!drawnById.has(id))motions.delete(id);
    for(const node of nodes){
      if(motions.has(node.id))continue;
      const state=motionAPI.create(node);
      if(!reducedMotion.matches)motionAPI.sample(state);
      motions.set(node.id,state);
    }
    if(hovered&&!drawnById.has(hovered.id)){hovered=null;svg.classList.remove('is-over-node');}
    if(!drawnById.has(roving))roving=drawnById.has(selected?.id)?selected.id:nodes[0]?.id||null;
    createGraphElements();
    replacingScene=false;
  }

  function graphViewport(){
    const rect=svg.getBoundingClientRect();
    let right=rect.right,bottom=rect.bottom;
    if(!drawer.hidden){
      const panel=drawer.getBoundingClientRect();
      if(innerWidth>700)right=Math.min(right,panel.left);
      else if(liveLayout)bottom=Math.min(bottom,panel.top);
    }else if(liveLayout&&model.graphCatalog.overview&&innerWidth>700&&!stage.classList.contains('graph-groups-collapsed')){
      const groups=$('#graph-groups');
      if(!groups.hidden)right=Math.min(right,groups.getBoundingClientRect().left-8);
    }
    if(liveLayout&&innerWidth<=700)bottom=Math.min(bottom,document.documentElement.clientHeight);
    const bounds={left:rect.left,right,top:rect.top,bottom};
    const matrix=svg.getScreenCTM(),inverse=matrix.inverse();
    const narrow=innerWidth<=700;
    const collapsed=stage.classList.contains('graph-groups-collapsed');
    const top=rect.top+(liveLayout?(selected||model.graphCatalog.active?94:52):0);
    const paddingBottom=liveLayout?(narrow?(selected?12:collapsed?78:56):selected?120:86):0;
    const content={
      left:rect.left+12,top,
      width:Math.max(40,right-rect.left-24),
      height:Math.max(40,bottom-top-paddingBottom),
    };
    return {matrix,inverse,bounds,drawerLeft:right,content};
  }

  const eventZoom=1.8;
  function layoutLiveScene(){
    if(!liveLayout||!stage.clientWidth||!stage.clientHeight)return false;
    const catalog=model.graphCatalog,{content,inverse,matrix}=graphViewport();
    const {left,top,width,height}=content;
    const target=focusTarget();
    const key=JSON.stringify([target?.id,Math.round(left),Math.round(top),Math.round(width),Math.round(height)]);
    if(sceneCatalog===catalog&&sceneKey===key)return false;
    sceneKey=key;sceneCatalog=catalog;
    const capacity=Math.min(60,Math.max(8,Math.floor(width*height/6900)));
    const scene=target?catalog.focusScene(target):catalog.overview?catalog.overviewScene(capacity):model;
    const event=focusedEvent();
    const candidates=scene.nodes.filter(node=>node.level!=='element'||(event&&node.parentId===event.id));
    const area=width*height;
    const primaryCount=candidates.filter(node=>node.graphTier===1).length;
    // Measure the graph that fits the current canvas, including the space lost to a panel.
    compactScene=primaryCount>=8&&primaryCount*32_000>area ||
      scene.edges.length>=24&&scene.edges.length*18_000>area;
    stage.dataset.compact=String(compactScene);
    const positions=target?liveLayout.focus(candidates,target.id,width,height,compactScene):
      liveLayout.overview(candidates,width,height,catalog.evidenceByEvent,compactScene);
    const scale=Math.hypot(matrix.a,matrix.b);
    const tierRadius=compactScene?[0,clamp(width/110,8,11),4,2.7,2.5]:[0,clamp(width/64,13,19),7,4,2.8];
    const spread=scale*(target?.level==='event'?eventZoom:1.24);
    const arranged=candidates.map(node=>{
      const point=positions.get(node.id);
      const xy=target?{x:W/2+(point.x-width/2)/spread,y:H/2+(point.y-height/2)/spread}:
        new DOMPoint(left+point.x,top+point.y).matrixTransform(inverse);
      return {...node,x:xy.x,y:xy.y,radius:(tierRadius[node.graphTier]||8)/scale};
    });
    const arrangedIds=new Set(arranged.map(node=>node.id));
    mountScene(arranged,scene.edges.filter(edge=>arrangedIds.has(edge.a)&&arrangedIds.has(edge.b)));
    if(catalog.overview&&!target){
      const counts=new Map();
      for(const node of arranged)if(node.graphTier===1)counts.set(node.kind,(counts.get(node.kind)||0)+1);
      catalog.visibleL2Counts=counts;
      window.dispatchEvent(new Event('workbench:graph-overview'));
    }
    return true;
  }

  function paint() {
    if(!stage.clientWidth||!stage.clientHeight)return;
    // Read layout once, before any SVG writes. Per-label getScreenCTM() after
    // changing styles used to force repeated style/layout work in this loop.
    const viewport=graphViewport();
    const {matrix,bounds,drawerLeft}=viewport;
    let context=activeContext();
    const depth=layer(),scale=Math.hypot(matrix.a,matrix.b),combined=scale*camera.k;
    const eventFocus=focusedEvent();
    const peek=liveLayout&&!selected&&hovered;
    if(peek){
      context=new Set([peek.id]);
      for(const edge of edges){
        if(edge.a===peek.id)context.add(edge.b);
        if(edge.b===peek.id)context.add(edge.a);
      }
    }
    const cameraTransform=`translate(${camera.x.toFixed(3)} ${camera.y.toFixed(3)}) scale(${camera.k.toFixed(4)})`;
    [world,motionLinks,motionGraphics].forEach(group=>attr(group,'transform',cameraTransform));
    stage.dataset.depth=depth;stage.dataset.selectedNode=selected?.id || '';
    if(liveLayout)stage.dataset.focusedEvent=eventFocus?.id||'';
    $('#zoom-value').textContent=Math.round(camera.k*100)+'%';
    $('#zoom-in').disabled=camera.k>=MAX_ZOOM-.001;$('#zoom-out').disabled=camera.k<=MIN_ZOOM+.001;
    $('#depth-hint').textContent=liveLayout?(focusedEvent()?'点击要素查看内容':selected?'点击关联事件查看细节':'点击事件展开要素'):(depth==='overview'?'全图 · 先看事件与关联内容':depth==='relations'?'关联 · 点击人物，点亮它串起的事件':'事件要素 · 查看每个光点的具体内容');
    if(liveLayout){
      $('#legacy-graph-legend').hidden=true;$('#graph-tier-legend').hidden=false;
      $('#graph-tier-elements').hidden=!eventFocus?.children?.length;
    }
    document.querySelectorAll('[data-scale]').forEach(button=>button.setAttribute('aria-pressed',String((Number(button.dataset.scale)<.9?'overview':Number(button.dataset.scale)<1.85?'relations':'detail')===depth)));
    visible.clear();layerVisible.clear();
    const points=new Map();
    nodes.forEach(node=>{
      const eligible=node.level!=='element'||(liveLayout?eventFocus?.id===node.parentId:depth!=='overview'||context?.has(node.id));
      if(eligible)layerVisible.add(node.id);
      const point=screenPoint(node,false,matrix);points.set(node.id,point);
      const margin=Math.max(32,size(node)*combined*4);
      const shown=eligible&&point.x>=bounds.left-margin&&point.x<=drawerLeft+margin&&point.y>=bounds.top-margin&&point.y<=bounds.bottom+margin;
      if(shown)visible.add(node.id);
      const g=graphics.get(node.id),r=size(node),linked=!context||context.has(node.id);
      const emphasized=node.id===selected?.id||node.id===hovered?.id||node.id===eventFocus?.id;
      const overview=stage.classList.contains('graph-group-mode');
      const pendingOpacity=liveLayout
        ?(context?.has(node.id)?.9:overview?.68:.5)
        :(context?.has(node.id)?.7:overview?.62:.28);
      let opacity=(pending(node)?pendingOpacity:1)*(linked?1:.16);
      if(liveLayout&&!context&&node.graphTier===3)opacity*=.75;
      if(compactScene&&emphasized)opacity=1;
      style(g.group,'display',shown?'':'none');
      if(compactScene)attr(g.group,'data-emphasized',emphasized);
      const hit=hits.get(node.id);style(hit,'display',shown?'':'none');attr(hit,'aria-hidden',!shown);
      if(!shown)return;
      style(g.group,'opacity',opacity);
      attr(g.ring,'r',node.radius+3/(scale*Math.sqrt(camera.k)));style(g.ring,'display',pending(node)?'':'none');
      if(g.image){
        style(g.image,'display',depth==='detail'||selected?.id===node.parentId?'':'none');
      }
      attr(hit.firstChild,'r',Math.max(r+2/combined,(liveLayout?(innerWidth<=700?16:13):10)/combined,g.image?.style.display===''?16/Math.sqrt(camera.k):0));
    });
    if(liveLayout&&haloScale!==combined){
      haloScale=combined;
      haloLimits.clear();
      // Measure against layout anchors so the halo edge stays stable during breathing and drift.
      const zoom=Math.sqrt(camera.k),clearance=4/(scale*zoom);
      for(const node of nodes){
        let limit=Infinity;
        for(const other of nodes){
          if(node===other)continue;
          const gap=Math.hypot(node.x-other.x,node.y-other.y)*zoom-other.radius-clearance;
          limit=Math.min(limit,gap);
        }
        haloLimits.set(node.id,Math.max(node.radius*1.1,limit));
      }
    }
    visibleEdges=[];
    edges.forEach(edge=>{
      const line=lines.get(edge.id);
      const isActive=peek?edge.a===peek.id||edge.b===peek.id:context?.has(edge.a)&&context?.has(edge.b);
      const a=points.get(edge.a),b=points.get(edge.b);
      // Keep crossing edges even when one or both endpoints are off screen.
      const shown=layerVisible.has(edge.a)&&layerVisible.has(edge.b)&&Math.max(a.x,b.x)>=bounds.left-32&&Math.min(a.x,b.x)<=drawerLeft+32&&Math.max(a.y,b.y)>=bounds.top-32&&Math.min(a.y,b.y)<=bounds.bottom+32;
      style(line,'display',shown?'':'none');if(!shown)return;
      visibleEdges.push(edge);
      const base=edge.kind==='element'?.23:edge.kind==='identity'?.19:['memory','evidence'].includes(edge.kind)?.38:.25;
      const opacity=compactScene
        ?(context?(isActive?.88:.045):base*.43)
        :(context?(isActive?(liveLayout?.86:.82):liveLayout?.22:.055):base);
      style(line,'opacity',(edge.pending?(liveLayout?.48:.28):1)*opacity);
      style(line,'stroke',isActive?(selected?.color||hovered?.color||'#d9e0e7'):'#aab3be');
      style(line,'strokeWidth',isActive?(compactScene?'1.25':'1.1'):'.65');attr(line,'data-highlighted',!!isActive);
    });
    const highlight=$('#node-highlights');highlight.replaceChildren();
    [...new Set([selected?.id,hovered?.id].filter(id=>visible.has(id)))].map(id=>drawnById.get(id)).forEach(node=>{
      highlight.append(el('circle',{class:'node-ring','data-ring-for':node.id,cx:node.x,cy:node.y,r:size(node)+(compactScene?4:5)/combined,
        style:`stroke:${node.color};opacity:${pending(node)?.32:1}`}));
    });
    if(liveLayout)paintLiveLabels(context,combined,viewport);
    else paintLabels(context,depth,combined,viewport);
    if(!visible.has(roving))setRoving(visible.has(selected?.id)?selected:nodes.find(node=>visible.has(node.id)));
    const priority=node=>(context?.has(node.id)?100:0)+(node.level==='l3'?55:node.level==='l2'?50:node.level==='l1'?45:node.level==='schema'?40:node.level==='event'?25:0);
    movingNodes=nodes.filter(node=>visible.has(node.id)).sort((a,b)=>priority(b)-priority(a)).slice(0,motionBudget);
    const moving=new Set(movingNodes.map(node=>node.id));
    movingEdges=visibleEdges.filter(edge=>moving.has(edge.a)||moving.has(edge.b));
    const move=(item,parent)=>{if(item.parentNode!==parent)parent.append(item);};
    const staticNodes=$('#graph-nodes'),staticLabels=$('#graph-labels'),staticLinks=$('#links');
    nodes.forEach(node=>{
      move(graphics.get(node.id).group,moving.has(node.id)?motionNodeLayer:staticNodes);
      move(labels.get(node.id).parentNode,moving.has(node.id)?motionLabels:staticLabels);
    });
    const movingEdgeIds=new Set(movingEdges.map(edge=>edge.id));
    edges.forEach(edge=>move(lines.get(edge.id),movingEdgeIds.has(edge.id)?motionLinks:staticLinks));
    $('#selection-info').hidden=!selected;
    if(selected){
      const count=model.allEventIdsFor(selected).length;
      $('#selection-text').textContent=selected.level==='schema'?`${selected.title} · ${selected.clues.length} 条线索`:
        ['l2','l3'].includes(selected.level)?`${selected.title} · ${count} 个关联事件${pending(selected)?` · ${reviewLabel(selected)}`:''}`:selected.title;
    }
    renderMotion(0);
  }
  function paintLabels(context,depth,combined,{matrix,inverse,bounds,drawerLeft}) {
    const occupied=[],nextLabels=new Set();
    const priority=node=>(selected?.id===node.id?200:0)+(context?.has(node.id)?80:0)+(node.level==='l3'?55:node.level==='l2'?50:node.level==='l1'?45:node.level==='schema'?40:node.level==='event'?25:0);
    [...nodes].sort((a,b)=>priority(b)-priority(a)).forEach(node=>{
      if(!visible.has(node.id))return;
      const linked=context?.has(node.id),label=labels.get(node.id);
      const show=['l1','l2','l3','schema'].includes(node.level)||node.level==='event'&&(Boolean(model.fixture)||depth==='detail'||node.connectionScore>=8||linked)||node.level==='element'&&(depth==='detail'||linked&&selected?.level==='event');
      if(!show)return;
      const point=screenPoint(node,true,matrix),font=node.level==='element'?10:11,r=size(node)*combined;
      const width=Math.min(220,label.textContent.length*font*.9),height=font+5;
      if(point.x<bounds.left-20||point.x>drawerLeft||point.y<bounds.top+90||point.y>bounds.bottom-70)return;
      const options=[[point.x+r+6,point.y-height/2],[point.x-width/2,point.y+r+6],[point.x-width-6-r,point.y-height/2],[point.x-width/2,point.y-r-height-5]];
      const box=options.map(([x,y])=>({x,y,width,height})).find(candidate=>candidate.x>=bounds.left+8&&candidate.x+width<drawerLeft-8&&!occupied.some(b=>candidate.x<b.x+b.width+6&&candidate.x+width+6>b.x&&candidate.y<b.y+b.height+4&&candidate.y+height+4>b.y));
      if(!box)return;
      occupied.push(box);nextLabels.add(node.id);const anchor=new DOMPoint(box.x,box.y+font).matrixTransform(inverse);
      attr(label,'x',(anchor.x-camera.x)/camera.k);attr(label,'y',(anchor.y-camera.y)/camera.k);
      style(label,'fontSize',font/combined+'px');style(label,'strokeWidth',3/combined+'px');
      style(label,'opacity',(pending(node)?(linked?.9:.55):1)*(context&&!linked?.23:1));style(label,'display','');
    });
    // Hide only labels that left the layout, rather than toggling every label
    // off and on before each camera or hover update.
    shownLabels.forEach(id=>{if(!nextLabels.has(id))style(labels.get(id),'display','none');});
    shownLabels=nextLabels;
  }
  const labelMeter=document.createElement('canvas').getContext('2d');
  const segmenter=typeof Intl.Segmenter==='function'?new Intl.Segmenter('zh',{granularity:'grapheme'}):null;
  const labelAnchors=new Map(),labelWidths=new Map();
  function measureLabel(title,font){
    const key=font+'|'+title;
    if(labelWidths.has(key))return labelWidths.get(key);
    labelMeter.font=font;
    const width=Math.ceil(labelMeter.measureText(title).width)+2;
    if(labelWidths.size>4000)labelWidths.clear();
    labelWidths.set(key,width);
    return width;
  }
  function fitLabel(title,font,width){
    if(measureLabel(title,font)<=width)return title;
    const characters=segmenter?Array.from(segmenter.segment(title),item=>item.segment):Array.from(title);
    let low=0,high=Math.min(30,characters.length-1);
    while(low<high){
      const next=Math.ceil((low+high)/2);
      if(measureLabel(characters.slice(0,next).join('')+'…',font)<=width)low=next;
      else high=next-1;
    }
    return low>=2?characters.slice(0,low).join('')+'…':'';
  }
  const boxesOverlap=(a,b,gapX=0,gapY=gapX)=>a.x<b.x+b.width+gapX&&
    a.x+a.width+gapX>b.x&&a.y<b.y+b.height+gapY&&a.y+a.height+gapY>b.y;
  const segmentBounds=(a,b)=>({x:Math.min(a.x,b.x),y:Math.min(a.y,b.y),width:Math.abs(a.x-b.x),height:Math.abs(a.y-b.y)});
  function distanceToSegment(a,b,point){
    const dx=b.x-a.x,dy=b.y-a.y;
    const t=clamp(((point.x-a.x)*dx+(point.y-a.y)*dy)/(dx*dx+dy*dy||1),0,1);
    return Math.hypot(point.x-a.x-t*dx,point.y-a.y-t*dy);
  }
  const crossesNode=(a,b,body)=>distanceToSegment(a,b,body)<body.r;
  function paintLiveLabels(context,combined,{matrix,inverse,content}){
    const {left,top,width,height}=content;
    const right=left+width,bottom=top+height;
    const onScreen=nodes.filter(node=>visible.has(node.id));
    const representative=new Set(),kinds=new Set(),points=new Map();
    const occupied=[],bodies=[],guideBounds=[];
    const peek=!selected&&visible.has(hovered?.id)?hovered:null;
    let longTermCount=0;
    for(const node of onScreen){
      const point=screenPoint(node,true,matrix),r=size(node)*combined;
      points.set(node.id,{point,r});
      if(!peek||context.has(node.id))bodies.push({id:node.id,x:point.x,y:point.y,r:r+4});
      if(node.graphTier===1){
        longTermCount++;
        if(!kinds.has(node.kind)){representative.add(node.id);kinds.add(node.kind);}
      }
    }
    // An overview reads as a constellation. Save a few captions for each kind of event
    // and give them more room at higher zoom or when fewer long-term memories are visible.
    const captionBudget=Math.round((compactScene?clamp(Math.round(width*height/51500),6,14):
      clamp(Math.round(width*height/100000),4,14))*Math.min(camera.k,compactScene?2.2:3));
    let remaining=compactScene&&!selected?captionBudget:Infinity;
    let longTermSlots=compactScene&&!selected&&!peek?Math.max(3,captionBudget-3):Infinity;
    const eventSlots=Math.max(0,captionBudget-Math.min(longTermCount,longTermSlots));
    const otherSlots=onScreen.some(node=>node.graphTier===3)?Math.ceil(eventSlots*.4):0;
    const linkedCount=onScreen.filter(node=>node.graphTier===2).length;
    const linkedSlots=Math.min(linkedCount,eventSlots-otherSlots);
    const slots={2:linkedSlots,3:eventSlots-linkedSlots};
    const eventCaptions=[];
    const captionSpacing=Math.min(140,width*.18)/Math.max(1,camera.k);
    const fontFamily=getComputedStyle(svg).fontFamily;
    const priority=node=>node.id===selected?.id?100:node.id===hovered?.id?95:node.id===focusTarget()?.id?90:
      representative.has(node.id)?70:node.graphTier===1?60:node.graphTier===2?40+Math.min(8,model.graphCatalog.evidenceByEvent.get(node.id)?.length||0):node.graphTier===4?35:20;
    const canPlace=box=>box.x>=left&&box.x+box.width<=right&&box.y>=top&&box.y+box.height<=bottom&&
      !occupied.some(other=>boxesOverlap(box,other,4,3))&&!guideBounds.some(other=>boxesOverlap(box,other,2))&&
      !bodies.some(body=>{
        const dx=Math.max(box.x-body.x,0,body.x-box.x-box.width),dy=Math.max(box.y-body.y,0,body.y-box.y-box.height);
        return dx*dx+dy*dy<body.r*body.r;
      });
    const toWorld=({x,y})=>{
      const p=new DOMPoint(x,y).matrixTransform(inverse);
      return [(p.x-camera.x)/camera.k,(p.y-camera.y)/camera.k];
    };
    const next=new Set();
    let guidesLeft=width>=700?2:1;
    let ordered=onScreen.sort((a,b)=>priority(b)-priority(a));
    if(compactScene&&!selected&&!peek){
      // Distribute primary captions across the visible map and memory types.
      // Ranking by the first record of each type alone leaves whole clusters anonymous.
      const pool=ordered.filter(node=>node.graphTier===1),primary=[],covered=new Set(),clearance=new Map();
      while(pool.length){
        let best=0,bestScore=-Infinity;
        pool.forEach((node,i)=>{
          const score=(covered.has(node.kind)?0:width)+(clearance.get(node.id)??width)+Math.min(12,node.events?.length||0)*2;
          if(score>bestScore){best=i;bestScore=score;}
        });
        const [node]=pool.splice(best,1);
        primary.push(node);covered.add(node.kind);
        const p=points.get(node.id).point;
        for(const other of pool){
          const q=points.get(other.id).point;
          clearance.set(other.id,Math.min(clearance.get(other.id)??width,Math.hypot(p.x-q.x,p.y-q.y)));
        }
      }
      ordered=[...primary,...ordered.filter(node=>node.graphTier!==1)];
    }
    ordered.forEach(node=>{
      const {point,r}=points.get(node.id);
      if(point.x<left-10||point.x>right+10||point.y<top-14||point.y>bottom+14)return;
      if((selected||peek)&&!context?.has(node.id))return;
      if(peek?.id===node.id)return; // The tooltip already shows the full title.
      if(!remaining||(node.graphTier===1&&!longTermSlots))return;
      const limited=!selected&&!peek&&node.id!==hovered?.id&&node.level==='event';
      if(limited&&(slots[node.graphTier]===0||eventCaptions.some(p=>Math.hypot(p.x-point.x,p.y-point.y)<captionSpacing)))return;
      const fontSize=node.id===focusTarget()?.id?14:node.graphTier===1?(compactScene?12:14):node.graphTier===3?11:12;
      const weight=node.graphTier===1?500:400;
      const font=weight+' '+fontSize+'px '+fontFamily;
      const limit=Math.min(node.graphTier===1?(compactScene?180:220):peek?216:180,width*.48);
      const title=String(graphTitle(node)||'').replace(/\s+/g,' ').trim();
      const supplied=String(node.raw?.short_title||node.shortTitle||'').trim();
      const variants=[...new Set([title,supplied,fitLabel(title,font,limit)].filter(Boolean))]
        .map(value=>({value,w:measureLabel(value,font)})).filter(({w})=>w<=limit);
      const smaller=[fitLabel(title,font,limit*.62),node.graphTier===4?node.title:''].filter(Boolean);
      const previous=peek?(point.x<points.get(peek.id).point.x?2:0):labelAnchors.get(node.id);
      const anchors=peek||node.graphTier===1||node.id===selected?.id||node.id===hovered?.id?[0,2,1,3,4,5,6,7]:[0,2,1,3];
      const order=anchors.includes(previous)?[previous,...anchors.filter(i=>i!==previous)]:anchors;
      const h=fontSize+6;
      function placeNear({value,w}){
        const gap=r+9;
        const diagonal=r*Math.SQRT1_2+7;
        const boxes=[[point.x+gap,point.y-h/2],[point.x-w/2,point.y+gap],
          [point.x-w-gap,point.y-h/2],[point.x-w/2,point.y-gap-h],
          [point.x+diagonal,point.y-diagonal-h],[point.x-w-diagonal,point.y+diagonal],
          [point.x+diagonal,point.y+diagonal],[point.x-w-diagonal,point.y-diagonal-h]];
        for(const index of order){
          const [x,y]=boxes[index],box={x,y,width:w,height:h};
          if(canPlace(box))return {value,box,index};
        }
      }
      function placeWithGuide({value,w}){
        if(!guidesLeft||![1,2].includes(node.graphTier))return;
        const outwardX=point.x<left+width/2?-1:1, outwardY=point.y<top+height/2?-1:1;
        for(const sx of [outwardX,-outwardX]){
          for(const sy of [outwardY,-outwardY]){
            const start={x:point.x+sx*(r+2)*Math.SQRT1_2,y:point.y+sy*(r+2)*Math.SQRT1_2};
            const elbow={x:start.x+sx*15,y:start.y+sy*15},tip={x:elbow.x+sx*8,y:elbow.y};
            const box={x:tip.x+(sx>0?4:-w-4),y:tip.y-h/2,width:w,height:h};
            const segments=[segmentBounds(start,elbow),segmentBounds(elbow,tip)];
            if(!canPlace(box)||segments.some(segment=>[...occupied,...guideBounds].some(other=>boxesOverlap(segment,other,2))))continue;
            if(bodies.some(body=>body.id!==node.id&&(crossesNode(start,elbow,body)||crossesNode(elbow,tip,body))))continue;
            return {value,box,guide:[start,elbow,tip],segments};
          }
        }
      }
      let placement;
      for(const variant of variants){
        placement=placeNear(variant);
        if(placement)break;
      }
      // An elbow only marks a title we could not fit alongside its own node.
      if(!placement)for(const variant of variants){
        placement=placeWithGuide(variant);
        if(placement)break;
      }
      if(!placement)for(const value of smaller){
        const w=measureLabel(value,font);
        if(w<=limit)placement=placeNear({value,w});
        if(placement)break;
      }
      if(!placement)return;
      const {value,box,index,guide,segments}=placement;
      occupied.push(box);next.add(node.id);
      if(index!==undefined&&!peek)labelAnchors.set(node.id,index);
      remaining--;
      if(node.graphTier===1)longTermSlots--;
      if(limited){slots[node.graphTier]--;eventCaptions.push(point);}
      const label=labels.get(node.id),[x,y]=toWorld({x:box.x,y:box.y+fontSize+1});
      if(label.textContent!==value)label.textContent=value;
      attr(label,'x',x);attr(label,'y',y);
      style(label,'fontSize',fontSize/combined+'px');style(label,'fontWeight',String(weight));
      style(label,'strokeWidth',3/combined+'px');style(label,'display','');
      style(label,'opacity',pending(node)&&!selected?'.82':'1');
      const guideElement=label.previousElementSibling;
      if(guide){
        guideBounds.push(...segments);guidesLeft--;
        attr(guideElement,'points',guide.map(point=>toWorld(point).join(',')).join(' '));
      }
      style(guideElement,'display',guide?'':'none');
    });
    shownLabels.forEach(id=>{
      if(next.has(id))return;
      const label=labels.get(id);
      style(label,'display','none');style(label.previousElementSibling,'display','none');
    });
    shownLabels=next;
  }
  // One clock drives spheres, edge endpoints, labels and hit areas together.
  // A node owns its elapsed time, so hover/resume never jumps to a global phase.
  function renderMotion(seconds) {
    const stopped=motionPaused||reducedMotion.matches||document.hidden||pointers.size>0;
    const factor=1/Math.sqrt(camera.k);
    const moving=new Set(movingNodes.map(node=>node.id));
    const updated=seconds>0?movingNodes:nodes.filter(node=>visible.has(node.id));
    updated.forEach(node=>{
      const state=motions.get(node.id),paused=stopped||!moving.has(node.id)||hovered?.id===node.id||keyboardNode?.id===node.id;
      motionAPI.advance(state,seconds,paused);
      const graphic=graphics.get(node.id);
      attr(graphic.group,'data-motion',paused?'paused':'running');
      if(seconds>0&&paused)return;
      const transform=`translate(${(state.x*factor).toFixed(4)} ${(state.y*factor).toFixed(4)})`;
      // Geometry stays in local units. One transform scales the whole sphere
      // instead of rewriting each body, rim, glint and image coordinate on zoom.
      attr(graphic.group,'transform',`${transform} translate(${node.x} ${node.y}) scale(${factor}) translate(${-node.x} ${-node.y})`);
      if(seconds===0)attr(hits.get(node.id),'transform',transform);
      if(shownLabels.has(node.id))attr(labels.get(node.id).parentNode,'transform',transform);
      // A small opacity change preserves breathing without creating hundreds
      // of per-node CSS filter surfaces on every animation frame.
      const primary=node.graphTier===1;
      const emphasized=compactScene&&graphic.group.dataset.emphasized==='true';
      const brightness=compactScene?(emphasized?.96:primary?.9:.78):.8;
      const haloRadius=compactScene?(emphasized?3.5:primary?3.3:2.6):['l2','l3'].includes(node.level)?3.3:node.level==='event'?3.8:4;
      const haloOpacity=compactScene?(emphasized?.72:primary?.66:.36):['l2','l3'].includes(node.level)?.7:node.level==='event'?.62:.66;
      style(graphic.material,'opacity',(brightness*state.brightness).toFixed(4));
      attr(graphic.halo,'r',Math.min(node.radius*haloRadius*state.glowScale,haloLimits.get(node.id)??Infinity));
      style(graphic.halo,'opacity',(haloOpacity*state.glow).toFixed(4));
    });
    (seconds>0?movingEdges:visibleEdges).forEach(edge=>{
      const line=lines.get(edge.id);
      const a=positionFor(byId.get(edge.a)),b=positionFor(byId.get(edge.b));
      attr(line,'x1',a.x.toFixed(4));attr(line,'y1',a.y.toFixed(4));attr(line,'x2',b.x.toFixed(4));attr(line,'y2',b.y.toFixed(4));
    });
    document.querySelectorAll('[data-ring-for]').forEach(ring=>{
      const state=motions.get(ring.dataset.ringFor);attr(ring,'transform',`translate(${state.x*factor} ${state.y*factor})`);
    });
  }
  function animate(now) {
    if(lastFrameTime===null)lastFrameTime=now;
    const seconds=(now-lastFrameTime)/1000;
    if(seconds>=1/30){
      renderMotion(seconds);lastFrameTime=now;
      if(canvasPointer&&!pointers.size&&!keyboardNode&&!$('#image-dialog').open){
        hoverAt(viewPoint(canvasPointer),canvasPointer,true);
      }
    }
    animationFrame=requestAnimationFrame(animate);
  }
  function updatePlayback() {
    cancelAnimationFrame(animationFrame);lastFrameTime=null;
    const stopped=motionPaused||reducedMotion.matches;
    stage.dataset.motion=reducedMotion.matches?'reduced':motionPaused?'paused':'running';
    const button=$('#motion-toggle');button.textContent=reducedMotion.matches?'静态显示':motionPaused?'继续动效':'暂停动效';
    button.disabled=reducedMotion.matches;button.setAttribute('aria-pressed',String(stopped));
    button.title=reducedMotion.matches?'遵循系统的减少动态效果设置':'暂停或继续星空的轻微漂浮与呼吸';
    renderMotion(0);if(!stopped&&!document.hidden&&stage.clientWidth)animationFrame=requestAnimationFrame(animate);
  }
  function setCamera(next) {
    camera.k=clamp(next.k,MIN_ZOOM,MAX_ZOOM);
    camera.x=clamp(next.x,W*(.12-camera.k),W*.88);camera.y=clamp(next.y,H*(.12-camera.k),H*.88);
    hideTooltip();paint();
  }
  function zoomAt(point,factor) {
    const k=clamp(camera.k*factor,MIN_ZOOM,MAX_ZOOM),x=(point.x-camera.x)/camera.k,y=(point.y-camera.y)/camera.k;
    setCamera({k,x:point.x-x*k,y:point.y-y*k});
  }
  function zoomAnchor() {
    const target=liveLayout?focusTarget():selected;
    const point=target&&drawnById.has(target.id)?positionFor(target):null;
    return point?{x:camera.x+point.x*camera.k,y:camera.y+point.y*camera.k}:lastPoint||{x:W/2,y:H/2};
  }
  function focusNode(node,k=camera.k) {
    if(liveLayout){
      if(!stage.clientWidth)return;
      const {content,inverse}=graphViewport(),point=drawnById.get(node.id);
      if(!point)return;
      const center=new DOMPoint(content.left+content.width/2,content.top+content.height/2).matrixTransform(inverse);
      const factor=1/Math.sqrt(k),state=motions.get(node.id);
      setCamera({k,x:center.x-point.x*k-state.x/factor,y:center.y-point.y*k-state.y/factor});
      return;
    }
    const scale=screenScale(),panel=!drawer.hidden&&innerWidth>700?drawer.getBoundingClientRect().width/scale:0;
    const state=motions.get(node.id),point={x:node.x+state.x/Math.sqrt(k),y:node.y+state.y/Math.sqrt(k)};
    setCamera({k,x:(W-panel)/2-point.x*k,y:H/2-point.y*k});
  }
  function keepVisible(node) {
    const point=screenPoint(node),bounds=svg.getBoundingClientRect();
    const right=!drawer.hidden&&innerWidth>700?drawer.getBoundingClientRect().left:bounds.right;
    if(point.x>right-35||point.x<bounds.left+35||point.y<bounds.top+110||point.y>bounds.bottom-80)focusNode(node);
  }
  function pick(point) {
    const x=(point.x-camera.x)/camera.k,y=(point.y-camera.y)/camera.k,scale=screenScale()*camera.k;
    let result=null,best=Infinity;
    nodes.forEach(node=>{
      if(!visible.has(node.id))return;
      const point=positionFor(node),distance=Math.hypot(point.x-x,point.y-y),radius=Number(hits.get(node.id).firstChild.getAttribute('r'));
      const score=distance<=size(node)?distance/radius*.1:distance*scale;
      if(distance<=radius&&score<best){best=score;result=node;}
    });return result;
  }
  function setRoving(node) {if(!node)return;hits.get(roving)?.setAttribute('tabindex','-1');roving=node.id;hits.get(roving)?.setAttribute('tabindex','0');}
  function hideTooltip(){tooltip.hidden=true;}
  function hoverAt(view,pointer,animation=false){
    const node=pick(view);
    if(animation&&node?.id===hovered?.id)return;
    if(liveLayout&&!selected&&hovered&&node?.id!==hovered.id){
      // Following an illuminated evidence line keeps the route visible.
      // Clicks still hit nodes only, and reaching a new star reads that star.
      const point={x:(view.x-camera.x)/camera.k,y:(view.y-camera.y)/camera.k};
      const start=positionFor(hovered);
      let closest=5/(screenScale()*camera.k),endpoint=null;
      for(const edge of visibleEdges){
        if(edge.a!==hovered.id&&edge.b!==hovered.id)continue;
        const id=edge.a===hovered.id?edge.b:edge.a;
        const gap=distanceToSegment(start,positionFor(drawnById.get(id)),point);
        if(gap<closest){closest=gap;endpoint=id;}
      }
      if(endpoint&&node?.id!==endpoint){
        hideTooltip();svg.classList.remove('is-over-node');return;
      }
    }
    setHovered(node,node?pointer:null);
  }
  function setHovered(node,position=null) {
    const changed=node?.id!==hovered?.id;
    if(changed){if(hovered)hits.get(hovered.id)?.removeAttribute('aria-describedby');hovered=node;paint();}
    svg.classList.toggle('is-over-node',!!node);
    if(node&&position&&hits.has(node.id)&&(changed||tooltip.hidden||!liveLayout)){hits.get(node.id).setAttribute('aria-describedby','node-tooltip');showTooltip(node,position);}
    else if(!node)hideTooltip();
  }
  function showTooltip(node,position) {
    const type=document.createElement('span');type.className='tooltip-type';
    const typeName=node.kind==='fact'?node.title:node.typeName;
    type.textContent=node.level==='l3'?'用户动态画像':node.level==='l1'?'L1 基础信息':['who','person'].includes(node.kind)?'人物':node.level==='event'?'事件':node.level==='schema'?'图式分类':`${node.level==='l2'?'长期记忆':'事件要素'} · ${typeName}`;
    tooltip.style.setProperty('--node-color',node.color);tooltip.replaceChildren(type);
    if(liveLayout){
      const title=document.createElement('strong');title.className='tooltip-title';
      title.textContent=graphTitle(node);tooltip.append(title);
    }
    tooltip.hidden=false;
    const rect=stage.getBoundingClientRect();
    const anchor=liveLayout?screenPoint(drawnById.get(node.id)):position;
    const x=anchor.clientX??anchor.x,y=anchor.clientY??anchor.y;
    const bounds=liveLayout?graphViewport().bounds:rect;
    if(liveLayout)tooltip.style.maxWidth=Math.max(40,Math.min(280,bounds.right-rect.left-16))+'px';
    const width=tooltip.offsetWidth,height=tooltip.offsetHeight;
    const boxAt=(sx,sy)=>({
      x:clamp(x+(sx>0?16:-width-16),bounds.left+8,Math.max(bounds.left+8,bounds.right-width-8)),
      y:clamp(y+(sy>0?14:-height-14),bounds.top+8,Math.max(bounds.top+8,bounds.bottom-height-8)),width,height,
    });
    let box=boxAt(1,1);
    if(liveLayout){
      const obstacles=[...shownLabels].map(id=>labels.get(id).getBoundingClientRect());
      const matrix=svg.getScreenCTM();
      const neighbors=new Set();
      for(const edge of visibleEdges){
        if(edge.a===node.id)neighbors.add(edge.b);
        if(edge.b===node.id)neighbors.add(edge.a);
      }
      for(const id of neighbors){
        const p=screenPoint(drawnById.get(id),false,matrix);
        obstacles.push({x:p.x-8,y:p.y-8,width:16,height:16});
        const step=Math.min(1,40/(Math.hypot(p.x-x,p.y-y)||1));
        obstacles.push({x:x+(p.x-x)*step-2,y:y+(p.y-y)*step-2,width:4,height:4});
      }
      const cost=b=>obstacles.filter(o=>boxesOverlap(b,o,3)).length;
      const candidates=[box,boxAt(-1,1),boxAt(1,-1),boxAt(-1,-1)];
      const centerX=clamp(x-width/2,bounds.left+8,Math.max(bounds.left+8,bounds.right-width-8));
      for(const above of [true,false]){
        candidates.push({x:centerX,y:clamp(y+(above?-height-40:40),bounds.top+8,Math.max(bounds.top+8,bounds.bottom-height-8)),width,height});
      }
      box=candidates.sort((a,b)=>cost(a)-cost(b))[0];
    }
    tooltip.style.left=(box.x-rect.left)+'px';
    tooltip.style.top=(box.y-rect.top)+'px';
  }
  function photoSVG(node) {
    const image=el('svg',{viewBox:node.crop.join(' '),preserveAspectRatio:'xMidYMid slice',role:'img','aria-label':'参考图中的展示缩略图'});
    image.append(el('image',{href:content.source,x:0,y:0,width:W,height:H}));return image;
  }
  const section=(heading,body)=>`<section class="detail-section"><h3>${esc(heading)}</h3>${body}</section>`;
  const relatedStatus=(left,right)=>edges.find(edge=>
    (edge.a===left&&edge.b===right||edge.a===right&&edge.b===left)
    &&edge.reviewStatus==='needs_review')?.statusLabel||'';
  const nodeButton=node=>`<button class="related-node" type="button" data-open-node="${esc(node.id)}">${esc(node.title)}<small>${esc(node.date||node.typeName)}${pending(node)?` · ${reviewLabel(node)}`:''}${selected&&relatedStatus(selected.id,node.id)?` · ${esc(relatedStatus(selected.id,node.id))}`:''}</small></button>`;
  const nodeList=ids=>`<div class="related-list">${ids.map(id=>byId.get(id)).filter(Boolean).map(nodeButton).join('')}</div>`;
  const linkedMemorySections=(ids,{count=false}={})=>{
    const longTerm=ids.filter(id=>byId.get(id)?.level==='l2');
    const profiles=ids.filter(id=>byId.get(id)?.level==='l3');
    return section(count?`关联长期记忆 · ${longTerm.length}`:'关联长期记忆',
      longTerm.length?nodeList(longTerm):'<p>暂无关联的长期记忆。</p>')
      +(profiles.length?section(count?`关联画像 · ${profiles.length}`:'关联画像',nodeList(profiles)):'');
  };
  function openNode(requested,{center=false}={}) {
    if(!requested)return;
    const node=requested.kind==='who'&&requested.entityId?byId.get(requested.entityId):requested;
    if(!liveLayout&&!graphics.has(node.id)){
      const url=new URL(location.href);
      url.searchParams.set('view','graph');url.searchParams.set('graph_node',node.id);
      url.searchParams.delete('graph_group');url.searchParams.delete('graph_page');
      location.assign(url);return;
    }
    const previousFocus=focusTarget()?.id;
    selected=node;hideTooltip();
    drawer.hidden=false;stage.classList.add('has-drawer');
    const newScene=layoutLiveScene();
    if(graphics.has(node.id))setRoving(drawnById.get(node.id));
    $('#drawer-kicker').textContent=caption(node);$('#drawer-title').textContent=node.title;
    const status=$('#drawer-status'),isPending=pending(node);
    status.hidden=Boolean(window.realEvalFixture);
    status.classList.toggle('pending',isPending);
    status.textContent=node.schemaMode?(isPending?'模式待认可':'已认可模式'):
      node.level==='schema'?'分类索引':node.evidenceReviewStatus==='needs_review'?'证据待核对':
      node.status==='model_organized'?'模型整理 · 当前有效':
      isPending?(window.dshLiveWorkbench?'历史未标注':'待复核'):'已确认';
    let body='';
    if(window.realEvalFixture){
      body=window.realEvalDetails.renderNode(node);
      if(node.level==='event')body+=`<button class="drawer-action" type="button" data-open-source="${esc(node.id)}">查看来源</button>`+section('事件要素',nodeList(node.children))+linkedMemorySections(node.memoryIds);
      else if(node.parentId)body+=section('所属事件',nodeList([node.parentId]));
    } else if(node.level==='schema') {
      body+=section(`图式线索 · ${node.clues.length}`,nodeList(node.clues));
      body+=section(`关联事件 · ${node.events.length}`,nodeList(node.events));
    } else if(node.level==='l1') {
      body+=`<p class="drawer-summary">${esc(node.raw?.field||'基础信息')}：${esc(node.raw?.value||node.description||'')}</p>`;
      if(node.raw?.evidence_text)body+=section('原话',`<p class="detail-value">${esc(node.raw.evidence_text)}</p>`);
      if(node.raw?.created_at)body+=`<p class="drawer-meta">记忆创建：${esc(node.raw.created_at)}</p>`;
      if(node.events.length)body+=section(`关联事件 · ${node.events.length}`,nodeList(node.events));
    } else if(['l2','l3'].includes(node.level)) {
      body+=`<p class="drawer-summary">${esc(node.description)}</p>`;
      if(node.schemaMode){
        body+=`<p class="drawer-meta">聚合置信度 ${window.workbenchDiscovery.schemaConfidence(node.confidence)}</p>
          <button type="button" class="drawer-action" data-open-schema-mode="${esc(node.schemaMode)}">查看详情</button>`;
      }
      if(node.kind==='person'){
        body+=`<div class="detail-kv"><span>关系分类</span><strong>${esc(node.relationship)}</strong></div><div class="detail-kv"><span>关系亲疏</span><strong>${esc(node.closeness)}</strong></div>`;
      }
      body+=`<div class="person-tags">${node.tags.map(tag=>`<span class="status-badge">${esc(tag)}</span>`).join('')}</div>`;
      body+=section(`关联事件 · ${node.events.length}`,nodeList(node.events));
      if(node.kind==='person')body+=section('在事件中的出现',node.events.map(id=>{const event=byId.get(id);return `<p class="value-row"><small>${esc(event.date)} · ${esc(event.title)}</small>${esc(event.who.filter(who=>who[1]===node.id).map(who=>who[0]).join('、'))}</p>`;}).join(''));
    } else if(node.level==='event') {
      body+=`<p class="drawer-meta">${esc(node.date)} · ${esc(node.source)}</p><p class="drawer-summary">${esc(node.summary)}</p>`;
      body+=section('事件文字',`<div class="event-text">${node.text.split('\n\n').map(text=>`<p>${esc(text)}</p>`).join('')}</div>`);
      body+=`<button class="drawer-action" type="button" data-open-source="${esc(node.id)}">查看来源</button>`;
      const experiences=node.children.map(id=>byId.get(id)).filter(child=>['emotion','body','thought','behavior'].includes(child.kind));
      if(experiences.length)body+=section('当时的体验',experiences.map(child=>`<p class="value-row"><small>${esc(child.typeName)}</small>${esc(child.value)}</p>`).join(''));
      body+=section('事件周围的要素',nodeList(node.children.filter(id=>!['emotion','body','thought','behavior','attachment'].includes(byId.get(id).kind))));
      if(!window.dshLiveWorkbench)body+=section('图片','<div class="photo-strip" id="drawer-photos"></div><p class="reference-note">参考图中的展示图片，不是这段虚构事件的真实附件。</p>');
      body+=linkedMemorySections(node.memoryIds,{count:true});
      body+=section(`关联事件 · ${node.relatedIds.length}`,nodeList(node.relatedIds));
      if(node.reviewRelatedIds?.length)body+=section(`证据待核对 · ${node.reviewRelatedIds.length}`,nodeList(node.reviewRelatedIds));
    } else {
      if(node.kind==='insight')body+=section('证据',`<p class="detail-value">${esc(node.basis)}</p>`)+section('需确认',`<p class="detail-value">${esc(node.value)}</p>`);
      else if(node.kind==='chain'&&node.raw)body+=`<p class="drawer-summary graph-chain-text">${esc(window.workbenchDiscovery?.chainText(node.raw)||node.value)}</p>`;
      else body+=`<p class="drawer-summary">${esc(node.value)}</p>`;
      if(node.kind==='who'&&!node.entityId)body+='<p class="scope-note">身份待确认</p>';
      if(node.kind==='attachment')body+='<div class="photo-strip" id="drawer-photos"></div><p class="reference-note">来自视觉参考图的展示图片。</p>';
      if(node.parentId)body+=section('所属事件',nodeList([node.parentId]));
    }
    body+='<div class="drawer-actions"><button type="button" class="drawer-action" id="locate-node">定位此节点</button><button type="button" class="drawer-action" id="explore-node">放大查看关联</button></div>';
    $('#drawer-body').innerHTML=body;$('#drawer-body').scrollTop=0;
    const photo=node.level==='event'?node.children.map(id=>byId.get(id)).find(child=>child.kind==='attachment'):node.kind==='attachment'?node:null;
    if(photo){const button=document.createElement('button');button.className='photo-button';button.type='button';button.setAttribute('aria-label','放大事件图片');button.append(photoSVG(photo));const text=document.createElement('span');text.textContent='点击放大图片';button.append(text);button.addEventListener('click',()=>openImage(photo));$('#drawer-photos').append(button);}
    if(liveLayout){
      const target=focusTarget();
      if(newScene||previousFocus!==target.id)focusNode(target,target.level==='event'?eventZoom:1.24);
      else paint();
    }else{
      if(center)focusNode(node);else keepVisible(node);paint();
    }
    $('#drawer-title').focus({preventScroll:true});
  }
  function openImage(node) {$('#image-title').textContent='事件图片 · 参考缩略图';$('#image-content').replaceChildren(photoSVG(node));$('#image-dialog').showModal();}
  function clearSelection() {
    selected=null;keyboardNode=null;canvasPointer=null;
    drawer.hidden=true;stage.classList.remove('has-drawer');
    layoutLiveScene();setHovered(null);hideTooltip();paint();
  }
  function resetView() {
    const url=new URL(location.href);
    const scope=['graph_group','graph_node','graph_page'];
    clearSelection();lastPoint=null;setCamera({x:0,y:0,k:1});svg.focus({preventScroll:true});
    if(scope.some(key=>url.searchParams.has(key))){
      scope.forEach(key=>url.searchParams.delete(key));
      location.replace(url);
    }
  }
  function startPan(point,startedOnNode=false){gesture={point,camera:{...camera},startedOnNode};pinch=null;}
  function startPinch(){const [a,b]=[...pointers.values()],mid={x:(a.x+b.x)/2,y:(a.y+b.y)/2};pinch={distance:Math.max(1,Math.hypot(a.x-b.x,a.y-b.y)),k:camera.k,anchor:{x:(mid.x-camera.x)/camera.k,y:(mid.y-camera.y)/camera.k}};moved=true;}
  svg.addEventListener('pointerdown',event=>{
    if(event.button!==0||pointers.size>=2)return;event.preventDefault();
    const point=viewPoint(event);lastPoint=point;keyboardNode=null;
    canvasPointer=event.pointerType==='touch'?null:{clientX:event.clientX,clientY:event.clientY};
    if(!pointers.size){const node=pick(point);setHovered(node);moved=false;startPan(point,Boolean(node));}
    pointers.set(event.pointerId,point);svg.setPointerCapture(event.pointerId);hideTooltip();if(pointers.size===2)startPinch();
  });
  svg.addEventListener('pointermove',event=>{
    const point=viewPoint(event);lastPoint=point;
    canvasPointer=event.pointerType==='touch'?null:{clientX:event.clientX,clientY:event.clientY};
    if(!pointers.has(event.pointerId)){if(pointers.size)return;keyboardNode=null;hoverAt(point,event);return;}
    pointers.set(event.pointerId,point);
    if(pointers.size===2&&pinch){const [a,b]=[...pointers.values()],mid={x:(a.x+b.x)/2,y:(a.y+b.y)/2},k=clamp(pinch.k*Math.hypot(a.x-b.x,a.y-b.y)/pinch.distance,MIN_ZOOM,MAX_ZOOM);setCamera({k,x:mid.x-pinch.anchor.x*k,y:mid.y-pinch.anchor.y*k});}
    else if(gesture){const dx=point.x-gesture.point.x,dy=point.y-gesture.point.y;if(Math.hypot(dx,dy)*screenScale()>5)moved=true;if(moved)setCamera({...gesture.camera,x:gesture.camera.x+dx,y:gesture.camera.y+dy});}
    svg.classList.toggle('is-dragging',moved);hideTooltip();
  });
  function finishPointer(event,cancelled=false){
    if(!pointers.has(event.pointerId))return;
    const click=!cancelled&&!moved&&pointers.size===1,point=click?viewPoint(event):null;
    const startedOnNode=gesture?.startedOnNode;
    pointers.delete(event.pointerId);if(svg.hasPointerCapture(event.pointerId))svg.releasePointerCapture(event.pointerId);
    if(pointers.size){moved=true;startPan([...pointers.values()][0]);}else{gesture=null;pinch=null;svg.classList.remove('is-dragging');}
    if(click){
      const node=pick(point);
      if(node){setHovered(node);openNode(node);}
      else if(!drawer.hidden&&!startedOnNode){
        const rect=svg.getBoundingClientRect();
        if(event.clientX>=rect.left&&event.clientX<rect.right&&event.clientY>=rect.top&&event.clientY<rect.bottom)resetView();
      }
    }
    if(!pointers.size&&canvasPointer&&!click&&!cancelled)setHovered(pick(viewPoint(canvasPointer)),canvasPointer);
    if(!pointers.size&&!canvasPointer)setHovered(keyboardNode);
  }
  svg.addEventListener('pointerup',event=>finishPointer(event));svg.addEventListener('pointercancel',event=>finishPointer(event,true));
  svg.addEventListener('lostpointercapture',event=>{if(pointers.has(event.pointerId))finishPointer(event,true);});
  svg.addEventListener('pointerleave',()=>{canvasPointer=null;if(!pointers.size){setHovered(keyboardNode);hideTooltip();}});
  svg.addEventListener('wheel',event=>{event.preventDefault();lastPoint=viewPoint(event);const unit=event.deltaMode===1?16:event.deltaMode===2?svg.clientHeight:1;zoomAt(lastPoint,Math.exp(-clamp(event.deltaY*unit,-240,240)*.0018));},{passive:false});
  svg.addEventListener('dblclick',event=>{event.preventDefault();const point=viewPoint(event);zoomAt(point,1.6);});
  window.addEventListener('blur',()=>{pointers.clear();gesture=null;pinch=null;canvasPointer=null;keyboardNode=null;setHovered(null);svg.classList.remove('is-dragging');hideTooltip();});
  svg.addEventListener('keydown',event=>{
    const node=drawnById.get(event.target.closest('[data-node-id]')?.dataset.nodeId);
    if(node&&['Enter',' '].includes(event.key)){event.preventDefault();openNode(node);return;}
    if(['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key)){
      event.preventDefault();const dx=event.key==='ArrowRight'?1:event.key==='ArrowLeft'?-1:0,dy=event.key==='ArrowDown'?1:event.key==='ArrowUp'?-1:0;
      if(node){const next=nodes.filter(other=>layerVisible.has(other.id)&&(other.x-node.x)*dx+(other.y-node.y)*dy>1).sort((a,b)=>Math.hypot(a.x-node.x,a.y-node.y)+Math.abs((a.x-node.x)*dy-(a.y-node.y)*dx)*2-Math.hypot(b.x-node.x,b.y-node.y)-Math.abs((b.x-node.x)*dy-(b.y-node.y)*dx)*2)[0];if(next){setRoving(next);keepVisible(next);hits.get(next.id).focus({preventScroll:true});}}
      else setCamera({...camera,x:camera.x-dx*55,y:camera.y-dy*55});
    }else if(['+','='].includes(event.key)){event.preventDefault();zoomAt(zoomAnchor(),1.25);}
    else if(event.key==='-'){event.preventDefault();zoomAt(zoomAnchor(),.8);}
    else if(['Home','0'].includes(event.key)){event.preventDefault();resetView();}
  });
  document.addEventListener('keydown',event=>{if(event.key==='Escape'&&stage.clientWidth&&!document.querySelector('dialog[open]')&&!drawer.hidden){event.preventDefault();resetView();}});
  $('#drawer-close').addEventListener('click',resetView);$('#clear-selection').addEventListener('click',liveLayout?resetView:clearSelection);
  $('#drawer-body').addEventListener('click',event=>{
    const source=event.target.closest('[data-open-source]');if(source)window.dispatchEvent(new CustomEvent('workbench:source',{detail:{eventId:source.dataset.openSource}}));
    const button=event.target.closest('[data-open-node]');if(button)openNode(byId.get(button.dataset.openNode),{center:true});
    if(event.target.closest('#locate-node')&&selected)focusNode(selected);
    if(event.target.closest('#explore-node')&&selected)focusNode(liveLayout?focusTarget():selected,2.6);
  });
  $('#zoom-in').addEventListener('click',()=>zoomAt(zoomAnchor(),1.25));$('#zoom-out').addEventListener('click',()=>zoomAt(zoomAnchor(),.8));$('#reset-view').addEventListener('click',resetView);
  document.querySelectorAll('[data-scale]').forEach(button=>button.addEventListener('click',()=>{const k=Number(button.dataset.scale);if(k<.9){clearSelection();setCamera({k,x:W*(1-k)/2,y:H*(1-k)/2});}else if(selected)focusNode(selected,k);else zoomAt(zoomAnchor(),k/camera.k);}));
  $('#show-original').addEventListener('click',()=>{$('#image-title').textContent='视觉参考图';const image=el('svg',{viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':'用户提供的原始网络参考图'});image.append(el('image',{href:content.source,width:W,height:H}));$('#image-content').replaceChildren(image);$('#image-dialog').showModal();});
  function showInfo(show){$('#graph-info').hidden=!show;$('#about-control').setAttribute('aria-expanded',String(show));}
  $('#about-control').addEventListener('click',()=>showInfo($('#graph-info').hidden));$('#hide-info').addEventListener('click',()=>showInfo(false));
  function updateGeometryCount(){
    const longTermCount=model.graphCatalog
      ?model.graphCatalog.fullNodes.filter(node=>node.graphTier===1).length
      :model.memories.filter(node=>node.level==='l2').length;
    const profileCount=model.memories.filter(node=>node.level==='l3').length;
    $('#geometry-count').textContent=`${model.memories.filter(node=>node.level==='l1').length} 条基础信息 · ${longTermCount} 条长期记忆${profileCount?` · ${profileCount} 份画像`:''} · ${model.events.length} 个事件 · ${nodes.filter(n=>n.level==='element').length} 个要素`;
  }
  updateGeometryCount();
  function refreshGraph(){
    const selectedId=selected?.id,wasOpen=!drawer.hidden;
    byId=model.byId;
    selected=null;hovered=null;keyboardNode=null;
    if(!liveLayout)mountScene(model.nodes,model.edges);
    updateGeometryCount();
    if(wasOpen&&selectedId&&(liveLayout?byId.has(selectedId):graphics.has(selectedId)))openNode(byId.get(selectedId));
    else clearSelection();
  }
  function reflow(){
    const changed=layoutLiveScene();
    if(changed&&selected)focusNode(focusTarget(),camera.k);
    else paint();
    hideTooltip();
  }
  $('#motion-toggle').addEventListener('click',()=>{motionPaused=!motionPaused;updatePlayback();});
  reducedMotion.addEventListener('change',updatePlayback);document.addEventListener('visibilitychange',updatePlayback);
  window.networkReferenceUI={openNode:(id,options={})=>openNode(byId.get(id),options),refresh:refreshGraph,reflow};
  window.addEventListener('workbench:view',()=>{canvasPointer=null;keyboardNode=null;reflow();setHovered(null);updatePlayback();});
  if(!liveLayout)createGraphElements();
  new ResizeObserver(reflow).observe(svg);
  reflow();updatePlayback();
})();
