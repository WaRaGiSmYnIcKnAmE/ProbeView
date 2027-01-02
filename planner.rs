// Build an ordered SWD plan once, before sampling. Emit counts, never device addresses.
use std::io::{self, BufRead};

fn main() -> io::Result<()> {
    let mut run = 0;
    let mut next = 0;
    for line in io::stdin().lock().lines() {
        let line = line?;
        let mut fields = line.split_whitespace();
        let address: u64 = fields.next().and_then(|x| x.parse().ok()).expect("address");
        let size: u64 = fields.next().and_then(|x| x.parse().ok()).expect("size");
        // Lower Cortex-M SRAM region only. Exclude bit-band aliases, external
        // memory, aggregates, SVD registers and non-word access widths.
        let word = fields.next() == Some("1")
            && (0x20000000..0x22000000).contains(&address)
            && address % 4 == 0
            && size == 4;
        if !word || address != next || address % 1024 == 0 {
            if run > 0 {
                println!("{}", run);
                run = 0;
            }
        }
        if word {
            run += 1;
            next = address + 4;
        } else {
            println!("1");
        }
    }
    if run > 0 {
        println!("{}", run);
    }
    Ok(())
}
