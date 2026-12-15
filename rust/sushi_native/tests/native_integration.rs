use sushi_native::port;

#[test]
fn double_clap_detects_broadband_and_rejects_tonal_whistle() {
    let sr = 16_000i64;
    let mut pcm_i16 = vec![3i16; 3200];
    let mut seed = 123456789_u64;
    for _ in 0..2 {
        for k in 0..480usize {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
            let rnd = (((seed >> 33) as f64) / f64::from(u32::MAX)) * 2.0 - 1.0;
            let hann = 0.5 * (1.0 - (2.0 * std::f64::consts::PI * (k as f64) / 479.0).cos());
            pcm_i16.push((rnd * hann * 0.8 * 32767.0) as i16);
        }
        pcm_i16.extend(std::iter::repeat_n(3i16, 4500));
    }
    let bytes: Vec<u8> = pcm_i16.iter().flat_map(|s| s.to_le_bytes()).collect();
    let events =
        port::double_clap_detect_i16_bytes(bytes, sr, 0.08, 5.0, 140.0, 150.0, 750.0, 2.0).unwrap();
    assert_eq!(events.len(), 1);
    assert!(events[0][3] >= 150.0 && events[0][3] <= 750.0);

    // Tonal 4200 Hz burst must be rejected
    let mut tone_i16 = vec![3i16; 3200];
    for _ in 0..2 {
        for k in 0..560usize {
            let t = (k as f64) / (sr as f64);
            let hann = 0.5 * (1.0 - (2.0 * std::f64::consts::PI * (k as f64) / 559.0).cos());
            let v = 0.2 * (2.0 * std::f64::consts::PI * 4200.0 * t).sin() * hann;
            tone_i16.push((v * 32767.0) as i16);
        }
        tone_i16.extend(std::iter::repeat_n(3i16, 4500));
    }
    let tone_bytes: Vec<u8> = tone_i16.iter().flat_map(|s| s.to_le_bytes()).collect();
    let tone_events =
        port::double_clap_detect_i16_bytes(tone_bytes, sr, 0.08, 5.0, 140.0, 150.0, 750.0, 2.0)
            .unwrap();
    assert!(tone_events.is_empty());
}

#[test]
fn honeytoken_scan_handles_duplicates_and_empty_tokens() {
    let hits = port::scan_honeytokens_plain(
        vec![
            "".to_string(),
            "ALPHA_123".to_string(),
            "ALPHA_123".to_string(),
            "BETA_456".to_string(),
        ],
        "context ALPHA_123 end".to_string(),
    )
    .unwrap();
    assert_eq!(hits, vec![1, 2]);
}
