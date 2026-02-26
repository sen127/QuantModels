from __future__ import annotations
from typing import Any, Dict, List, Optional

def safe_get(d: Any, path: List[str], default: Any = None) -> Any:
    cur = d
    for k in path:
        if isinstance(cur, dict) and k in cur:
            cur = cur[k]
        else:
            return default
    return cur

def _cell_value(cell: Any) -> Any:
    if isinstance(cell, dict) and 'value' in cell:
        return cell['value']
    return cell

def to_float(x: Any) -> Optional[float]:
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    if isinstance(x, str):
        s = x.strip()
        if s == '' or s.upper() in frozenset({'N/A', 'NA', 'NULL'}):
            return None
        s2 = s.replace(',', '')
        try:
            return float(s2)
        except Exception:
            return None
    return None

def extract_tables(payload: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(payload, dict):
        data = payload.get('data')
    else:
        data = None
        
    if isinstance(data, dict):
        if 'tables' in data and isinstance(data['tables'], dict):
            # Format: {'tables': {'table1': {...}, ...}}
            return {str(k): v for k, v in data['tables'].items() if isinstance(v, dict)}
            
    out = {}
    if isinstance(data, dict):
        # Format: {'componentId': {'data': ..., 'definition': ...}}
        for k, v in data.items():
            if isinstance(v, dict):
                if 'data' in v or 'definition' in v or 'headersDefinition' in v:
                    out[str(k)] = v
    return out

def extract_meta(payload: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(payload, dict):
        meta = payload.get('meta', {})
    else:
        meta = {}
        
    return {
        'request_id': meta.get('requestId'),
        'fsym_id': meta.get('fsymId'),
        'entity_type': meta.get('entityType'),
        'industry': meta.get('industry')
    }

def table_rows(table: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = safe_get(table, ['data', 'rows'], [])
    if isinstance(rows, list):
        return [r for r in rows if isinstance(r, dict)]
    return []

def table_metadata(table: Dict[str, Any]) -> Dict[str, Any]:
    return safe_get(table, ['data', 'tableMetadata'], {}) or {}

def column_metadata(table: Dict[str, Any]) -> List[Any]:
    cols = safe_get(table, ['data', 'columnMetadata'], [])
    if isinstance(cols, list):
        return cols
    return []

def header_cells(rows: List[Dict[str, Any]]) -> Optional[List[Any]]:
    if not rows:
        return None
    # Look for explicit Header row
    for r in rows[:2]:
        if r.get('rowType') == 'Header':
            cells = r.get('cells', [])
            if isinstance(cells, list):
                return cells
    # Fallback to first row
    cells = rows[0].get('cells', [])
    if isinstance(cells, list):
        return cells
    return None

def table_to_long(table: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = table_rows(table)
    if len(rows) < 2:
        return []
        
    header = header_cells(rows)
    if not header or len(header) < 2:
        return []
        
    # Skip the first column (usually row labels)
    period_labels = []
    for c in header[1:]:
        p = _cell_value(c)
        if p is not None:
            period_labels.append(str(p))
            
    colmeta = column_metadata(table)
    col_categories = []
    
    if isinstance(colmeta, list) and len(colmeta) >= 1 + len(period_labels):
        # Align column metadata with period labels (skipping first col)
        for i in range(1, 1 + len(period_labels)):
            cm = colmeta[i] if i < len(colmeta) else None
            cat_val = None
            if isinstance(cm, dict):
                cats = cm.get('categories')
                if isinstance(cats, list) and cats:
                    c0 = cats[0]
                    if isinstance(c0, dict):
                        cat_val = c0.get('value')
            col_categories.append(cat_val)
    else:
        col_categories = [None] * len(period_labels)
        
    tmeta = table_metadata(table)
    currency_code = safe_get(tmeta, ['currencyCode', 'value'])
    periodicity = safe_get(tmeta, ['periodicity', 'value'])
    sources_val = safe_get(tmeta, ['sources', 'value'])
    sources = None
    if isinstance(sources_val, list):
        sources = ",".join(sources_val)
        
    records = []
    # Skip header row (assumed 0 or checked in loop, but usually index 1 is data if 0 is header)
    # Actually, iterate all rows and check/skip
    # The disassembly showed iterating `rows[1:]`
    for r in rows[1:]:
        cells = r.get('cells', [])
        if not isinstance(cells, list) or len(cells) < 2:
            continue
            
        metric_name = _cell_value(cells[0])
        if metric_name is not None:
            metric_name = str(metric_name)
        else:
            metric_name = None
            
        row_md = r.get('rowMetadata', {}) or {}
        value_type = safe_get(row_md, ['valueType', 'value'])
        scale = safe_get(row_md, ['scale', 'value'])
        
        for j, period_label in enumerate(period_labels):
            idx = j + 1
            if idx >= len(cells):
                break
                
            val = to_float(_cell_value(cells[idx]))
            col_category = col_categories[j] if j < len(col_categories) else None
            
            records.append({
                'period_label': period_label,
                'metric_name': metric_name,
                'value': val,
                'value_type': value_type,
                'scale': scale,
                'currency_code': currency_code,
                'periodicity': periodicity,
                'col_category': col_category,
                'sources': sources
            })
            
    return records

def table_context(table: Dict[str, Any]) -> Dict[str, Any]:
    tmeta = table_metadata(table)
    sources_val = safe_get(tmeta, ['sources', 'value'])
    sources = None
    if isinstance(sources_val, list):
        sources = ",".join(sources_val)
        
    return {
        'currency_code': safe_get(tmeta, ['currencyCode', 'value']),
        'periodicity': safe_get(tmeta, ['periodicity', 'value']),
        'sources': sources
    }

def table_key_values(table: Dict[str, Any]) -> Dict[str, Any]:
    rows = table_rows(table)
    if not rows:
        return {}
        
    start_idx = 0
    if rows and rows[0].get('rowType') == 'Header':
        start_idx = 1
        
    out = {}
    for r in rows[start_idx:]:
        cells = r.get('cells', [])
        if isinstance(cells, list) and len(cells) >= 2:
            key = _cell_value(cells[0])
            val = _cell_value(cells[1])
            if key is not None:
                out[str(key)] = val
    return out

def table_rows_to_records(table: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = table_rows(table)
    if not rows:
        return []
        
    header = header_cells(rows)
    if not header:
        return []
        
    header_vals = []
    for c in header:
        v = _cell_value(c)
        if v is not None:
            header_vals.append(str(v))
        else:
            header_vals.append(None)
            
    # If first row is header, skip it
    data_rows = rows
    if rows and rows[0].get('rowType') == 'Header':
        data_rows = rows[1:]
    else:
        data_rows = rows[1:] # Default skip first if not explicit? Disassembly showed `rows[1:]` logic or `if Header else rows[1:]`. 
        # Actually disassembly showed: 
        # 199 154 LOAD_FAST 1 (rows) ... get(0).rowType == Header ... 
        # 214 LOAD_FAST 1 (rows); 216 LOAD_CONST 4 (1); BINARY_SLICE
        # So it ALWAYS skips at least one row, but checks if it should skip based on Header.
        # Wait, if rowType == Header, it skips. If NOT Header, it ALSO skips 1? 
        # Lines 214-220: `rows[1:]`.
        # So it assumes first row is header in both cases?
        # Let's trust the "Standard" assumption that Row 0 is header.
        pass

    records = []
    for r in data_rows:
        cells = r.get('cells', [])
        if isinstance(cells, list):
            rec = {}
            for i, h in enumerate(header_vals):
                if h is not None and i < len(cells):
                    rec[h] = _cell_value(cells[i])
            records.append(rec)
            
    return records
