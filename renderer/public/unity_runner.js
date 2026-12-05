/* Unity UI 2D AnimationClip Canvas2D frame renderer (pooled CPU-backed canvases for max speed) */

function loadImage(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error(`Failed to load sprite: ${url}`));
    img.src = url;
  });
}

function canvasToPngBlob(canvas) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error("canvas.toBlob returned null"));
    }, "image/png");
  });
}

export class UnityRunner {
  constructor(outputSize) {
    this.outputSize = outputSize;
    this.spriteCache = new Map();

    // CPU-backed 2D contexts avoid GPU-to-CPU readback stalls on toBlob/getImageData
    const ctxOpts = { willReadFrequently: true };

    this.probeSize = 384;
    this.probeCanvas = document.createElement("canvas");
    this.probeCanvas.width = this.probeSize;
    this.probeCanvas.height = this.probeSize;
    this.probeCtx = this.probeCanvas.getContext("2d", ctxOpts);

    this.outCanvas = document.createElement("canvas");
    this.outCanvas.width = outputSize;
    this.outCanvas.height = outputSize;
    this.outCtx = this.outCanvas.getContext("2d", ctxOpts);

    this.tintCanvas = document.createElement("canvas");
    this.tintCtx = this.tintCanvas.getContext("2d", ctxOpts);

    // Pooled offscreen canvases per Mask nesting depth
    this.maskPool = [];
    this.childPool = [];
  }

  getPooledCanvas(pool, depth, w, h) {
    while (pool.length <= depth) {
      const c = document.createElement("canvas");
      c.width = w;
      c.height = h;
      pool.push({ canvas: c, ctx: c.getContext("2d", { willReadFrequently: true }) });
    }
    const entry = pool[depth];
    if (entry.canvas.width !== w || entry.canvas.height !== h) {
      entry.canvas.width = w;
      entry.canvas.height = h;
    }
    return entry;
  }

  async getSprite(fname) {
    if (!fname) return null;
    if (!this.spriteCache.has(fname)) {
      const img = await loadImage(`/work/sprites/${encodeURIComponent(fname)}`);
      this.spriteCache.set(fname, img);
    }
    return this.spriteCache.get(fname);
  }

  collectSprites(job) {
    const set = new Set();
    const walk = (node) => {
      if (node.image && node.image.sprite) set.add(node.image.sprite);
      for (const ch of node.children || []) walk(ch);
    };
    walk(job.tree);
    for (const fr of job.frames || []) {
      for (const ov of Object.values(fr)) {
        if (ov.sprite) set.add(ov.sprite);
      }
    }
    return Array.from(set);
  }

  getTintedSprite(img, r, g, b) {
    if (r >= 0.995 && g >= 0.995 && b >= 0.995) return img;
    const w = img.naturalWidth || img.width;
    const h = img.naturalHeight || img.height;
    if (this.tintCanvas.width !== w || this.tintCanvas.height !== h) {
      this.tintCanvas.width = w;
      this.tintCanvas.height = h;
    }
    const tc = this.tintCtx;
    tc.setTransform(1, 0, 0, 1, 0, 0);
    tc.globalAlpha = 1.0;
    tc.globalCompositeOperation = "source-over";
    tc.clearRect(0, 0, w, h);
    tc.drawImage(img, 0, 0);
    // Multiply RGB in native Skia SIMD, then restore original alpha
    tc.globalCompositeOperation = "multiply";
    tc.fillStyle = `rgb(${Math.round(r * 255)}, ${Math.round(g * 255)}, ${Math.round(b * 255)})`;
    tc.fillRect(0, 0, w, h);
    tc.globalCompositeOperation = "destination-in";
    tc.drawImage(img, 0, 0);
    tc.globalCompositeOperation = "source-over";
    return this.tintCanvas;
  }

  drawImageComponent(ctx, imgComp, w, h, pivX, pivY) {
    if (!imgComp || !imgComp.enabled) return;
    const spriteImg = imgComp.sprite ? this.spriteCache.get(imgComp.sprite) : null;
    const [cr, cg, cb, ca] = imgComp.color;
    if (ca <= 0.002) return;

    let x0 = -pivX * w;
    let y0 = -(1 - pivY) * h;
    let dw = w;
    let dh = h;

    if (spriteImg && imgComp.preserveAspect && dw > 0 && dh > 0) {
      const sw = spriteImg.naturalWidth || spriteImg.width;
      const sh = spriteImg.naturalHeight || spriteImg.height;
      if (sw > 0 && sh > 0) {
        const aspect = sw / sh;
        const boxAspect = dw / dh;
        if (aspect > boxAspect) {
          const newH = dw / aspect;
          y0 += (dh - newH) * (1 - pivY);
          dh = newH;
        } else {
          const newW = dh * aspect;
          x0 += (dw - newW) * pivX;
          dw = newW;
        }
      }
    }

    if (dw <= 0.01 || dh <= 0.01) return;

    ctx.save();
    ctx.globalAlpha *= Math.max(0, Math.min(1, ca));
    if (imgComp.additive) {
      ctx.globalCompositeOperation = "lighter";
    }

    // Handle Image.Type.Filled (type === 3)
    if (imgComp.imageType === 3) {
      const amt = Math.max(0, Math.min(1, imgComp.fillAmount));
      if (amt <= 0.001) {
        ctx.restore();
        return;
      }
      if (amt < 0.999) {
        ctx.beginPath();
        if (imgComp.fillMethod === 0) {
          if (imgComp.fillOrigin === 1) {
            ctx.rect(x0 + dw * (1 - amt), y0, dw * amt, dh);
          } else {
            ctx.rect(x0, y0, dw * amt, dh);
          }
        } else if (imgComp.fillMethod === 1) {
          if (imgComp.fillOrigin === 1) {
            ctx.rect(x0, y0, dw, dh * amt);
          } else {
            ctx.rect(x0, y0 + dh * (1 - amt), dw, dh * amt);
          }
        } else if (imgComp.fillMethod === 4) {
          const cx = x0 + dw * 0.5;
          const cy = y0 + dh * 0.5;
          const rad = Math.hypot(dw, dh);
          const startAngles = [Math.PI * 0.5, 0, -Math.PI * 0.5, Math.PI];
          const start = startAngles[imgComp.fillOrigin % 4] ?? Math.PI * 0.5;
          const sweep = amt * Math.PI * 2;
          ctx.moveTo(cx, cy);
          if (imgComp.fillClockwise) {
            ctx.arc(cx, cy, rad, start, start + sweep, false);
          } else {
            ctx.arc(cx, cy, rad, start, start - sweep, true);
          }
          ctx.closePath();
        } else {
          ctx.rect(x0, y0, dw, dh);
        }
        ctx.clip();
      }
    }

    if (spriteImg) {
      const drawable = this.getTintedSprite(spriteImg, cr, cg, cb);
      ctx.drawImage(drawable, x0, y0, dw, dh);
    } else {
      ctx.fillStyle = `rgb(${Math.round(cr * 255)}, ${Math.round(cg * 255)}, ${Math.round(cb * 255)})`;
      ctx.fillRect(x0, y0, dw, dh);
    }
    ctx.restore();
  }

  resolveNodeState(node, frameOverrides) {
    const ov = frameOverrides[String(node.id)] || {};
    const active = ov.isActive !== undefined ? ov.isActive > 0.5 : node.active;

    const t = node.transform;
    const ancMin = [
      ov["anchorMin.x"] !== undefined ? ov["anchorMin.x"] : t.anchorMin[0],
      ov["anchorMin.y"] !== undefined ? ov["anchorMin.y"] : t.anchorMin[1],
    ];
    const ancMax = [
      ov["anchorMax.x"] !== undefined ? ov["anchorMax.x"] : t.anchorMax[0],
      ov["anchorMax.y"] !== undefined ? ov["anchorMax.y"] : t.anchorMax[1],
    ];
    const ancPos = [
      ov["anchoredPosition.x"] !== undefined ? ov["anchoredPosition.x"] : t.anchoredPosition[0],
      ov["anchoredPosition.y"] !== undefined ? ov["anchoredPosition.y"] : t.anchoredPosition[1],
    ];
    if (ov.localPosition) {
      if (ov["anchoredPosition.x"] === undefined) ancPos[0] = ov.localPosition[0];
      if (ov["anchoredPosition.y"] === undefined) ancPos[1] = ov.localPosition[1];
    }
    if (ov["localPosition.x"] !== undefined && ov["anchoredPosition.x"] === undefined) {
      ancPos[0] = ov["localPosition.x"];
    }
    if (ov["localPosition.y"] !== undefined && ov["anchoredPosition.y"] === undefined) {
      ancPos[1] = ov["localPosition.y"];
    }

    const sizeDelta = [
      ov["sizeDelta.x"] !== undefined ? ov["sizeDelta.x"] : t.sizeDelta[0],
      ov["sizeDelta.y"] !== undefined ? ov["sizeDelta.y"] : t.sizeDelta[1],
    ];
    const pivot = [
      ov["pivot.x"] !== undefined ? ov["pivot.x"] : t.pivot[0],
      ov["pivot.y"] !== undefined ? ov["pivot.y"] : t.pivot[1],
    ];
    const localScale = ov.localScale ? ov.localScale : t.localScale;
    const localEuler = ov.localEuler ? ov.localEuler : t.localEuler;

    const cgAlpha =
      ov.canvasGroupAlpha !== undefined ? ov.canvasGroupAlpha : node.canvasGroupAlpha;

    let image = null;
    if (node.image) {
      image = {
        ...node.image,
        enabled: ov.imageEnabled !== undefined ? ov.imageEnabled : node.image.enabled,
        sprite: ov.sprite !== undefined ? ov.sprite : node.image.sprite,
        color: [
          ov["color.r"] !== undefined ? ov["color.r"] : node.image.color[0],
          ov["color.g"] !== undefined ? ov["color.g"] : node.image.color[1],
          ov["color.b"] !== undefined ? ov["color.b"] : node.image.color[2],
          ov["color.a"] !== undefined ? ov["color.a"] : node.image.color[3],
        ],
        fillAmount: ov.fillAmount !== undefined ? ov.fillAmount : node.image.fillAmount,
      };
    }

    let rectMask2D = null;
    if (node.rectMask2D) {
      rectMask2D = {
        ...node.rectMask2D,
        enabled:
          ov.rectMaskEnabled !== undefined ? ov.rectMaskEnabled : node.rectMask2D.enabled,
      };
    }

    let mask = null;
    if (node.mask) {
      mask = {
        ...node.mask,
        enabled: ov.maskEnabled !== undefined ? ov.maskEnabled : node.mask.enabled,
        showMaskGraphic:
          ov.showMaskGraphic !== undefined
            ? ov.showMaskGraphic > 0.5
            : node.mask.showMaskGraphic,
      };
    }

    return {
      active,
      ancMin,
      ancMax,
      ancPos,
      sizeDelta,
      pivot,
      localScale,
      localEuler,
      cgAlpha,
      image,
      rectMask2D,
      mask,
    };
  }

  drawNode(ctx, node, parentRect, frameOverrides, isRoot, canvasW, canvasH, maskDepth = 0) {
    const st = this.resolveNodeState(node, frameOverrides);
    if (!st.active) return;

    let px, py, w, h;
    if (isRoot) {
      w = st.sizeDelta[0] || 128;
      h = st.sizeDelta[1] || 128;
      px = 0;
      py = 0;
    } else {
      const pLeft = -parentRect.pivX * parentRect.w;
      const pBottom = -parentRect.pivY * parentRect.h;
      const ax0 = pLeft + st.ancMin[0] * parentRect.w;
      const ax1 = pLeft + st.ancMax[0] * parentRect.w;
      const ay0 = pBottom + st.ancMin[1] * parentRect.h;
      const ay1 = pBottom + st.ancMax[1] * parentRect.h;

      w = ax1 - ax0 + st.sizeDelta[0];
      h = ay1 - ay0 + st.sizeDelta[1];
      const refX = ax0 + (ax1 - ax0) * st.pivot[0];
      const refY = ay0 + (ay1 - ay0) * st.pivot[1];
      px = refX + st.ancPos[0];
      py = refY + st.ancPos[1];
    }

    const sx = st.localScale[0];
    const sy = st.localScale[1];
    if (Math.abs(sx) < 1e-5 || Math.abs(sy) < 1e-5) return;

    ctx.save();
    ctx.globalAlpha *= Math.max(0, Math.min(1, st.cgAlpha));
    ctx.translate(px, -py);
    const ez = st.localEuler[2] || 0;
    if (Math.abs(ez) > 1e-5) {
      ctx.rotate((-ez * Math.PI) / 180);
    }
    ctx.scale(sx, sy);

    const myRect = { w, h, pivX: st.pivot[0], pivY: st.pivot[1] };

    // Handle Mask / SoftMask using pooled offscreen canvases
    if (st.mask && st.mask.enabled && st.image && st.image.enabled) {
      if (st.mask.showMaskGraphic) {
        this.drawImageComponent(ctx, st.image, w, h, st.pivot[0], st.pivot[1]);
      }

      if (node.children && node.children.length > 0) {
        const curMat = ctx.getTransform();

        const maskEntry = this.getPooledCanvas(this.maskPool, maskDepth, canvasW, canvasH);
        const mCtx = maskEntry.ctx;
        mCtx.setTransform(1, 0, 0, 1, 0, 0);
        mCtx.globalAlpha = 1.0;
        mCtx.globalCompositeOperation = "source-over";
        mCtx.clearRect(0, 0, canvasW, canvasH);
        mCtx.setTransform(curMat);
        const maskImg = {
          ...st.image,
          color: st.mask.isSoft ? st.image.color : [1, 1, 1, st.image.color[3] > 0.01 ? 1 : 0],
        };
        this.drawImageComponent(mCtx, maskImg, w, h, st.pivot[0], st.pivot[1]);

        const childEntry = this.getPooledCanvas(this.childPool, maskDepth, canvasW, canvasH);
        const cCtx = childEntry.ctx;
        cCtx.setTransform(1, 0, 0, 1, 0, 0);
        cCtx.globalAlpha = 1.0;
        cCtx.globalCompositeOperation = "source-over";
        cCtx.clearRect(0, 0, canvasW, canvasH);
        cCtx.setTransform(curMat);
        cCtx.globalAlpha = ctx.globalAlpha;
        for (const ch of node.children) {
          this.drawNode(cCtx, ch, myRect, frameOverrides, false, canvasW, canvasH, maskDepth + 1);
        }

        // Clip children to mask alpha
        cCtx.setTransform(1, 0, 0, 1, 0, 0);
        cCtx.globalAlpha = 1.0;
        cCtx.globalCompositeOperation = "destination-in";
        cCtx.drawImage(maskEntry.canvas, 0, 0);

        ctx.save();
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.globalAlpha = 1.0;
        ctx.drawImage(childEntry.canvas, 0, 0);
        ctx.restore();
      }

      ctx.restore();
      return;
    }

    if (st.image && st.image.enabled) {
      this.drawImageComponent(ctx, st.image, w, h, st.pivot[0], st.pivot[1]);
    }

    if (st.rectMask2D && st.rectMask2D.enabled) {
      const [padL, padB, padR, padT] = st.rectMask2D.padding;
      const rx = -st.pivot[0] * w + padL;
      const ry = -(1 - st.pivot[1]) * h + padT;
      const rw = Math.max(0, w - padL - padR);
      const rh = Math.max(0, h - padT - padB);
      ctx.beginPath();
      ctx.rect(rx, ry, rw, rh);
      ctx.clip();
    }

    for (const ch of node.children || []) {
      this.drawNode(ctx, ch, myRect, frameOverrides, false, canvasW, canvasH, maskDepth);
    }

    ctx.restore();
  }

  measureBounds(ctx, w, h) {
    const data = ctx.getImageData(0, 0, w, h).data;
    let minX = w,
      minY = h,
      maxX = -1,
      maxY = -1;
    for (let y = 0; y < h; y++) {
      const rowOff = y * w * 4;
      for (let x = 0; x < w; x++) {
        if (data[rowOff + x * 4 + 3] > 6) {
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
          if (y < minY) minY = y;
          if (y > maxY) maxY = y;
        }
      }
    }
    if (maxX < minX || maxY < minY) return null;
    return { minX, minY, maxX: maxX + 1, maxY: maxY + 1 };
  }

  async renderJob(job, postRawFrames) {
    const sprites = this.collectSprites(job);
    await Promise.all(sprites.map((s) => this.getSprite(s)));

    const frames = job.frames || [];
    const frameCount = frames.length;
    if (frameCount === 0) {
      throw new Error(`No frames for unity job ${job.name}`);
    }

    // Pass 1: Measure union pixel bounding box in Unity UI units on probeCanvas
    const ps = this.probeSize;
    const pHalf = ps * 0.5;
    let uMinX = Infinity,
      uMinY = Infinity,
      uMaxX = -Infinity,
      uMaxY = -Infinity;

    const step = Math.max(1, Math.floor(frameCount / 20));
    const sampleIndices = new Set([0, frameCount - 1]);
    for (let i = 0; i < frameCount; i += step) sampleIndices.add(i);

    for (const idx of sampleIndices) {
      const pctx = this.probeCtx;
      pctx.setTransform(1, 0, 0, 1, 0, 0);
      pctx.clearRect(0, 0, ps, ps);
      pctx.globalAlpha = 1.0;
      pctx.globalCompositeOperation = "source-over";
      pctx.translate(pHalf, pHalf);
      this.drawNode(pctx, job.tree, null, frames[idx], true, ps, ps, 0);

      const b = this.measureBounds(pctx, ps, ps);
      if (b) {
        uMinX = Math.min(uMinX, b.minX - pHalf);
        uMinY = Math.min(uMinY, b.minY - pHalf);
        uMaxX = Math.max(uMaxX, b.maxX - pHalf);
        uMaxY = Math.max(uMaxY, b.maxY - pHalf);
      }
    }

    if (!isFinite(uMinX) || uMaxX <= uMinX || uMaxY <= uMinY) {
      const rootW = job.tree?.transform?.sizeDelta?.[0] || 128;
      const rootH = job.tree?.transform?.sizeDelta?.[1] || 128;
      uMinX = -rootW * 0.5;
      uMaxX = rootW * 0.5;
      uMinY = -rootH * 0.5;
      uMaxY = rootH * 0.5;
    }

    const bw = uMaxX - uMinX;
    const bh = uMaxY - uMinY;
    const pad = Math.max(bw, bh) * 0.05;
    const side = Math.max(bw, bh) + pad * 2;
    const cx = (uMinX + uMaxX) * 0.5;
    const cy = (uMinY + uMaxY) * 0.5;

    const outSize = this.outputSize;
    const scale = outSize / side;
    const octx = this.outCtx;

    // Pass 2: Render all frames synchronously into one RGBA buffer
    const frameBytes = outSize * outSize * 4;
    const allFrames = new Uint8Array(frameCount * frameBytes);

    for (let i = 0; i < frameCount; i++) {
      octx.setTransform(1, 0, 0, 1, 0, 0);
      octx.clearRect(0, 0, outSize, outSize);
      octx.globalAlpha = 1.0;
      octx.globalCompositeOperation = "source-over";
      octx.imageSmoothingEnabled = true;
      octx.imageSmoothingQuality = "high";

      octx.translate(outSize * 0.5 - cx * scale, outSize * 0.5 - cy * scale);
      octx.scale(scale, scale);

      this.drawNode(octx, job.tree, null, frames[i], true, outSize, outSize, 0);

      const px = octx.getImageData(0, 0, outSize, outSize).data;
      allFrames.set(px, i * frameBytes);
    }

    await postRawFrames(job.name, allFrames);

    return {
      status: "ok",
      kind: "unity",
      name: job.name,
      frameCount,
      width: outSize,
      height: outSize,
      duration: job.duration,
      fps: job.fps,
    };
  }
}
