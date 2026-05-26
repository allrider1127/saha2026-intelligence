import pandas as pd
import os

# CONFIG
EXCEL_DATA = "saha2026co.xlsx"
CURRENT_RESULTS = "istanbul_official_firms.txt"
RECOVERY_TARGETS = "recovery_list.txt"

def main():
    print("🔄 Analyzing missing targets...")
    
    # 1. Load full Excel list (Focusing on Column 0: Company Name)
    df = pd.read_excel(EXCEL_DATA)
    # We only care about Turkish firms for now
    all_turkish_firms = df[df['Ülke'] == 'Türkiye'].iloc[:, 0].dropna().unique().tolist()
    
    # 2. Load what you've already verified as Istanbul
    if os.path.exists(CURRENT_RESULTS):
        with open(CURRENT_RESULTS, "r") as f:
            # Clean the lines (remove headers and whitespace)
            verified = [line.strip().upper() for line in f.readlines() if "---" not in line]
    else:
        verified = []

    # 3. Find the "Unaccounted For" companies
    # We use a broad check here because some companies were marked '❌ No' correctly
    # But those that 'Skipped' or 'Errored' need a second look.
    
    # For a more surgical recovery, we can manually check against 
    # companies we KNOW are in Istanbul but were missed (like İTÜ).
    
    missing_targets = []
    for firm in all_turkish_firms:
        if firm.upper() not in verified:
            missing_targets.append(firm)

    # 4. Save the list of potential misses
    with open(RECOVERY_TARGETS, "w") as f:
        for firm in missing_targets:
            f.write(f"{firm}\n")

    print(f"📊 Total Turkish Firms in Excel: {len(all_turkish_firms)}")
    print(f"✅ Verified Istanbul Firms so far: {len(verified)}")
    print(f"🆘 Potential Misses/Skipped/Other Cities: {len(missing_targets)}")
    print(f"📝 Recovery list saved to: {RECOVERY_TARGETS}")

if __name__ == "__main__":
    main()
