"""
drome-dxf-render — microserviço stateless DXF → SVG (ezdxf).

Segue o padrão do Gotenberg no ecossistema: um sidecar HTTP de conversão,
chamado pelo drome-graphql via axios (env DXF_RENDER_URL). NÃO guarda estado.

Receita de render (validada com o cliente — ver memória plant-svg-vector-layer):
  - backend SVG do ezdxf, lineweight RELATIVE_FIXED
  - hatch_policy=IGNORE  → mata os "donuts" de textura de parede
  - filtro de vegetação  → remove blocos-símbolo minúsculos repetidos em massa
                           + blocos/camadas com nome de paisagismo
  - pós-processa stroke-width → 30 (o backend SVG do ezdxf IGNORA lineweight_scaling;
    ABSOLUTE honraria as espessuras pesadas → blobs. 30 = hairline fino/fiel ao QCAD)
"""
import re
import tempfile
from collections import Counter

import ezdxf
from ezdxf import recover
from ezdxf.bbox import extents
from ezdxf.addons.drawing import Frontend, RenderContext, config, svg, layout
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import Response

app = FastAPI(title="drome-dxf-render", version="1.0")

# teto local: ezdxf expande o doc a vários× o arquivo em memória; rejeita cedo
# p/ não estourar o limite do container (1Gi). Alinhado ao maxFileSize do graphql.
MAX_UPLOAD_BYTES = 100 * 1024 * 1024

# nomes (bloco/camada) tratados como vegetação/paisagismo → removidos.
# NÃO inclua "PLANTA": em pt-BR é "planta baixa" (o próprio desenho), não vegetação.
VEG_KW = ("VASO", "ARV", "ARB", "VEGET", "ARVORE", "PAISAG", "LANDSCAP",
          "ARBORIZ", "MATO", "GRAMA", "JARDIM", "SHRUB", "TREE", "BUSH", "GARDEN")


def _is_veg(name: str) -> bool:
    # casa por TOKEN + prefixo, não substring: senão MATO⊂FORMATO, GRAMA⊂DIAGRAMA,
    # TREE⊂STREET derrubariam layers/blocos legítimos. ponytail: heurística;
    # nomes acentuados (ÁRVORE) podem escapar — upgrade: unidecode nos tokens.
    tokens = re.findall(r"[A-Z0-9]+", (name or "").upper())
    return any(tok.startswith(k) for tok in tokens for k in VEG_KW)


def _read_doc(path: str):
    # ezdxf.readfile lê DXF binário (AC1032/2018) e ASCII limpo; recover só p/ DXF "torto"
    try:
        return ezdxf.readfile(path)
    except Exception:
        doc, _ = recover.readfile(path)
        return doc


def render_dxf_to_svg(path: str, stroke_width: int = 30) -> str:
    doc = _read_doc(path)
    msp = doc.modelspace()

    # --- filtro de vegetação ---
    counts = Counter(e.dxf.name for e in msp.query("INSERT"))
    _size: dict[str, float] = {}

    def blk_size(name: str) -> float:
        if name not in _size:
            try:
                bb = extents(doc.blocks.get(name), fast=True)
                _size[name] = max(bb.extmax.x - bb.extmin.x, bb.extmax.y - bb.extmin.y) if bb.has_data else 1e9
            except Exception:
                _size[name] = 1e9
        return _size[name]

    for e in list(msp.query("INSERT")):
        n = e.dxf.name
        # ponytail: blk_size mede a DEFINIÇÃO do bloco (ignora escala do INSERT); um
        # símbolo pequeno inserido em escala grande pode escapar/cair aqui. Mantido
        # assim de propósito — a saída atual foi validada com o cliente. Upgrade se
        # necessário: multiplicar por max(|xscale|,|yscale|) do INSERT.
        if _is_veg(n) or (counts[n] > 100 and blk_size(n) < 0.45):
            msp.delete_entity(e)
    for lay in doc.layers:
        if _is_veg(lay.dxf.name):
            lay.off()

    # --- render SVG ---
    cfg = config.Configuration(
        lineweight_scaling=1.0,
        lineweight_policy=config.LineweightPolicy.RELATIVE_FIXED,
        background_policy=config.BackgroundPolicy.WHITE,
        hatch_policy=config.HatchPolicy.IGNORE,
    )
    backend = svg.SVGBackend()
    Frontend(RenderContext(doc), backend, config=cfg).draw_layout(msp)
    data = backend.get_string(layout.Page(0, 0, layout.Units.mm, margins=layout.Margins.all(0)))

    # backend SVG ignora lineweight_scaling → stroke fixo; força a espessura escolhida
    data = re.sub(r"stroke-width:\s*[0-9.]+", f"stroke-width: {stroke_width}", data)
    return data


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/convert")
async def convert(file: UploadFile = File(...), stroke: int = Query(30, ge=1, le=2000)):
    """DXF (multipart 'file') → SVG (image/svg+xml). `stroke` opcional (default 30)."""
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="arquivo vazio")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="DXF muito grande")
    # ezdxf lê melhor de arquivo (binário/ASCII) do que de stream em memória
    with tempfile.NamedTemporaryFile(suffix=".dxf") as tmp:
        tmp.write(raw)
        tmp.flush()
        try:
            svg_str = render_dxf_to_svg(tmp.name, stroke)
        except Exception as e:  # DXF inválido/ilegível
            raise HTTPException(status_code=422, detail=f"falha ao converter DXF: {e}")
    return Response(content=svg_str, media_type="image/svg+xml")
