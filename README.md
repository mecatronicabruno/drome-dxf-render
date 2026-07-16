# drome-dxf-render

Microserviço stateless **DXF → SVG** (Python + [ezdxf](https://ezdxf.mozman.at/)).
Segue o padrão do **Gotenberg** no ecossistema: um sidecar HTTP de conversão,
chamado pelo `drome-graphql` via `axios` (env `DXF_RENDER_URL`). Não guarda estado.

## Por que existe

Plantas baixas chegam como **DWG** (o cliente converte pra **DXF** manualmente).
O front não consegue renderizar DXF com fidelidade; o `ezdxf` (Python) faz. Este
serviço recebe o DXF e devolve um SVG fino e limpo pronto pro editor de plantas.

## API

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/health` | `{"status":"ok"}` |
| `POST` | `/convert` | multipart `file` (DXF) → `image/svg+xml`. Query opcional `stroke` (default `30`). |

Exemplo:
```bash
curl -F file=@planta.dxf "http://localhost:8000/convert?stroke=30" -o planta.svg
```

## Receita de render (validada com o cliente)

- backend SVG do ezdxf, `lineweight_policy=RELATIVE_FIXED`
- `hatch_policy=IGNORE` → remove os "donuts" pretos (HATCH de textura de parede que o ezdxf renderiza mal)
- **filtro de vegetação**: remove INSERTs de blocos-símbolo minúsculos repetidos em massa (`count > 100 && bbox < 0.45`) + blocos/camadas com nome de paisagismo (VASO/ÁRVORE/PAISAG/…)
- **pós-processa `stroke-width` → `30`**: o backend SVG do ezdxf **ignora** `lineweight_scaling` (sai sempre `150`, grosso → blobs); `ABSOLUTE` honraria as espessuras pesadas (também blobs). `30` = hairline fino/fiel ao que o QCAD mostra.

## Dev local

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
uvicorn app:app --reload --port 8000
```

## Deploy

Imagem via `.github/workflows/container-builder.yaml` (padrão do ecossistema → OCIR).

Manifests OKE em **`oke-manifestos/production/drome-dxf-render/`** (deployment/service/
application/kustomization; internal-only ClusterIP:8000, sem env — stateless). O configmap do
`drome-graphql` já traz `DXF_RENDER_URL: http://drome-dxf-render.production.svc.cluster.local:8000`.

Bootstrap (1ª vez, sem app-of-apps no repo — igual aos outros serviços):
```bash
kubectl apply -f oke-manifestos/production/drome-dxf-render/application.yaml   # registra a Application no ArgoCD
```
Depois: build/push da imagem (CI) → ArgoCD sincroniza; `argocd-image-updater` mantém o tag
`prod-YYYYMMDD-HHMM`. Env nova no graphql → rollout restart.

> Render é CPU-bound e pode dar picos de memória (DXF/SVG grandes em memória) — por isso
> o serviço é **isolado** do graphql (não é `child_process`); limites de memória próprios
> e `replicas > 1` se importar muitas plantas em paralelo.
