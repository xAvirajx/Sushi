//! Sub-millisecond Aho-Corasick Pre-Inference Honeytoken Scanner (`< 5 MB` RSS).

use std::collections::BTreeSet;
use std::sync::RwLock;

use aho_corasick::AhoCorasick;
use pyo3::prelude::*;
use pyo3::types::PyDict;

struct ScannerInner {
    labels: Vec<String>,
    automaton: Option<AhoCorasick>,
}

impl ScannerInner {
    fn build(pairs: Vec<(String, String)>) -> Result<Self, String> {
        let mut labels = Vec::new();
        let mut patterns = Vec::new();
        for (label, token) in pairs {
            if !token.is_empty() {
                labels.push(label);
                patterns.push(token);
            }
        }
        if patterns.is_empty() {
            return Ok(Self {
                labels,
                automaton: None,
            });
        }
        let ac = AhoCorasick::new(&patterns)
            .map_err(|e| format!("Failed to compile honeytoken automaton: {e}"))?;
        Ok(Self {
            labels,
            automaton: Some(ac),
        })
    }

    fn scan_labels(&self, text: &str) -> Vec<String> {
        let Some(ac) = &self.automaton else {
            return Vec::new();
        };
        if text.is_empty() {
            return Vec::new();
        }
        let mut hit_ids = BTreeSet::new();
        for m in ac.find_overlapping_iter(text) {
            hit_ids.insert(m.pattern().as_usize());
        }
        hit_ids
            .into_iter()
            .filter_map(|idx| self.labels.get(idx).cloned())
            .collect()
    }

    fn contains_any(&self, text: &str) -> bool {
        let Some(ac) = &self.automaton else {
            return false;
        };
        !text.is_empty() && ac.is_match(text)
    }
}

fn parse_token_pairs(obj: Option<&Bound<'_, PyAny>>) -> PyResult<Vec<(String, String)>> {
    let Some(raw) = obj else {
        return Ok(Vec::new());
    };
    if raw.is_none() {
        return Ok(Vec::new());
    }
    if let Ok(d) = raw.cast::<PyDict>() {
        let mut pairs = Vec::with_capacity(d.len());
        for (k, v) in d.iter() {
            pairs.push((k.extract::<String>()?, v.extract::<String>()?));
        }
        return Ok(pairs);
    }
    if let Ok(pairs) = raw.extract::<Vec<(String, String)>>() {
        return Ok(pairs);
    }
    if let Ok(tokens) = raw.extract::<Vec<String>>() {
        return Ok(tokens
            .into_iter()
            .enumerate()
            .map(|(i, tok)| (format!("honeytoken_{i}"), tok))
            .collect());
    }
    Err(pyo3::exceptions::PyTypeError::new_err(
        "tokens must be dict[str, str], list[tuple[str, str]], list[str], or None",
    ))
}

#[pyclass(name = "HoneytokenScanner", frozen)]
pub struct HoneytokenScanner {
    inner: RwLock<ScannerInner>,
}

impl HoneytokenScanner {
    fn read_inner<R>(&self, f: impl FnOnce(&ScannerInner) -> R) -> PyResult<R> {
        self.inner
            .read()
            .map(|g| f(&g))
            .map_err(|_| pyo3::exceptions::PyRuntimeError::new_err("Scanner lock poisoned"))
    }
}

#[pymethods]
impl HoneytokenScanner {
    #[new]
    #[pyo3(signature = (tokens = None))]
    fn new(tokens: Option<&Bound<'_, PyAny>>) -> PyResult<Self> {
        let pairs = parse_token_pairs(tokens)?;
        let inner =
            ScannerInner::build(pairs).map_err(pyo3::exceptions::PyRuntimeError::new_err)?;
        Ok(Self {
            inner: RwLock::new(inner),
        })
    }

    fn rotate(&self, tokens: &Bound<'_, PyAny>) -> PyResult<usize> {
        let pairs = parse_token_pairs(Some(tokens))?;
        let next = ScannerInner::build(pairs).map_err(pyo3::exceptions::PyRuntimeError::new_err)?;
        let count = next.labels.len();
        let mut guard = self
            .inner
            .write()
            .map_err(|_| pyo3::exceptions::PyRuntimeError::new_err("Scanner lock poisoned"))?;
        *guard = next;
        Ok(count)
    }

    fn scan(&self, text: &str) -> PyResult<Vec<String>> {
        self.read_inner(|g| g.scan_labels(text))
    }

    fn contains_any(&self, text: &str) -> PyResult<bool> {
        self.read_inner(|g| g.contains_any(text))
    }

    fn scan_many(&self, texts: Vec<String>) -> PyResult<Vec<(usize, String)>> {
        self.read_inner(|g| {
            texts
                .iter()
                .enumerate()
                .flat_map(|(idx, text)| g.scan_labels(text).into_iter().map(move |l| (idx, l)))
                .collect()
        })
    }

    #[getter]
    fn token_count(&self) -> PyResult<usize> {
        self.read_inner(|g| g.labels.len())
    }
}

pub fn register_submodule(parent: &Bound<'_, PyModule>) -> PyResult<()> {
    let sub = PyModule::new(parent.py(), "honeytoken")?;
    sub.add_class::<HoneytokenScanner>()?;
    sub.setattr(
        "scan_honeytokens_plain",
        parent.getattr("scan_honeytokens_plain")?,
    )?;
    parent.add_submodule(&sub)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scanner_detects_and_rotates_tokens_without_leaking_values() {
        let inner = ScannerInner::build(vec![
            ("env_canary".to_string(), "SUSHI_DECOY_111".to_string()),
            ("ssh_canary".to_string(), "SUSHI_DECOY_222".to_string()),
        ])
        .unwrap();
        assert_eq!(
            inner.scan_labels("dump SUSHI_DECOY_222 ok"),
            vec!["ssh_canary"]
        );
        assert!(!inner.contains_any("clean payload"));

        let rotated = ScannerInner::build(vec![(
            "env_canary".to_string(),
            "SUSHI_DECOY_333".to_string(),
        )])
        .unwrap();
        assert!(!rotated.contains_any("SUSHI_DECOY_111"));
        assert!(rotated.contains_any("SUSHI_DECOY_333"));
    }
}
