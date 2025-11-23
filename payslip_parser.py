import pandas as pd
import pdfplumber
import re
import os
import io
from typing import List, Dict, Any

# --- CONFIGURATION ---
# IMPORTANT: Use the exact directory path you provided.
PAYSLIP_DIRECTORY = r'G:\My Drive\06 - Tax\01 - Payslips etc'
OUTPUT_DIRECTORY = r'./payslip_output' # Creates a folder named 'payslip_output' in the script's directory

# --- CORE PARSING HELPERS ---

def clean_money(text):
    """Removes $, commas, and returns a float."""
    if isinstance(text, str):
        text = text.replace('$', '').replace(',', '').strip()
    try:
        return float(text)
    except:
        return 0.0

def find_line_index(lines, keyword):
    """Finds the index of a line containing a specific keyword."""
    for i, line in enumerate(lines):
        if keyword.upper() in line.upper():
            return i
    return -1

# --- CORE PARSING FUNCTION ---

def parse_payslip(pdf_file_content: bytes, file_name: str) -> Dict[str, pd.DataFrame]:
    """
    Parses a single PDF file (binary content) and extracts Headers, Line Items, and Leave Balances.
    """
    
    all_raw_lines = []
    
    try:
        with pdfplumber.open(io.BytesIO(pdf_file_content)) as pdf:
            page = pdf.pages[0]
            raw_text = page.extract_text(x_tolerance=1)
            all_raw_lines = [
                line.strip() for line in raw_text.split('\n') 
                if line.strip() and not line.strip().isdigit() and not line.strip().startswith("P a g e")
            ]
    except Exception as e:
        print(f"  Error processing file {file_name} during extraction: {e}")
        return {}
    
    
    # 1. ROBUST DATE FINDER
    pay_date = None
    date_regex = re.compile(r'(\d{1,2})\s?/\s?(\d{1,2})\s?/\s?(\d{4})')
    
    for line in all_raw_lines[:10]:
        matches = date_regex.findall(line)
        if matches:
            pay_date_str = "/".join(matches[-1])
            try:
                pay_date = pd.to_datetime(pay_date_str, format='%d/%m/%Y').date()
            except ValueError:
                pay_date = pay_date_str 
    
    # 2. Extract Headers (Net Pay, Total Tax)
    headers = {
        'FileName': file_name,
        'PayDate': pay_date,
        'NetPay': 0.0,
        'TotalTax': 0.0
    }
    raw_text_single_string = " ".join(all_raw_lines)
    net_pay_match = re.search(r'Net Pay.*?(\$?[\d,]+\.\d{2})', raw_text_single_string, re.IGNORECASE)
    tax_match = re.search(r'Total Deduction:\s*(\$?[\d,]+\.\d{2})', raw_text_single_string, re.IGNORECASE)

    if net_pay_match: headers['NetPay'] = clean_money(net_pay_match.group(1))
    if tax_match: headers['TotalTax'] = clean_money(tax_match.group(1))

    # 3. Extract Line Items (Income/Deductions)
    
    line_items = []
    start_index = find_line_index(all_raw_lines, "PAYMENTS")
    end_index = find_line_index(all_raw_lines, "LEAVE BALANCES")
    
    if start_index == -1: start_index = 0
    if end_index == -1: end_index = len(all_raw_lines)
    
    active_lines = all_raw_lines[start_index + 1: end_index]
    money_regex = re.compile(r'(\$?[\d,]+\.\d{2})')

    # Function to process a chunk of tokens into a single record
    def process_chunk(chunk_tokens, raw_line, item_type, file_name, pay_date):
        chunk_money = money_regex.findall(" ".join(chunk_tokens))
        if not chunk_money: return None
            
        amount_raw = chunk_money[-1] # Last money token is the current amount
        ytd_raw = chunk_money[0] if len(chunk_money) >= 2 else None # First money token is YTD

        # Clean Description
        desc_parts = [
            p for p in chunk_tokens 
            if not money_regex.match(p) 
            and p.upper() not in ["TAX", "DEDUCTION", "SUPERANNUATION", "TOTAL", "PAYMENTS", "TO", "SALARIES"]
        ]
        description = " ".join(desc_parts).strip()
        
        # Override type based on definitive keywords in the chunk
        if any(term in description.upper() for term in ["TAX", "DEDUCTION", "SUPERANNUATION"]):
            item_type = "Deduction" 

        return {
            'FileName': file_name,
            'PayDate': pay_date,
            'Type': item_type,
            'Description': description if description else item_type, # Use type if description is empty
            'Amount': clean_money(amount_raw),
            'YTD_Raw': ytd_raw,
            'RawLine': raw_line
        }

    for raw_line in active_lines:
        if not raw_line or "TOTAL" in raw_line.upper(): continue

        parts = raw_line.split()
        money_tokens = money_regex.findall(raw_line)
            
        # --- NEW SPLIT LOGIC: Handle Merged Lines ---
        is_merged = False
        
        # Heuristic: If 3+ money tokens AND a deduction keyword is present, assume merged.
        if len(money_tokens) >= 3 and any(term in raw_line.upper() for term in ["TAX", "DEDUCTION", "SUPERANNUATION"]):
            is_merged = True
            
        if is_merged:
            split_index = -1
            
            # Find the split point: the first occurrence of a known deduction keyword
            for i, part in enumerate(parts):
                if part.upper() in ["TAX", "DEDUCTION", "SUPERANNUATION"]:
                    split_index = i
                    break
            
            if split_index != -1:
                # Income part (e.g., SALARIES YTD, SALARIES Current)
                income_chunk = parts[:split_index]
                # Deduction part (e.g., Tax YTD, Tax Current)
                deduction_chunk = parts[split_index:]
                
                income_record = process_chunk(income_chunk, raw_line, "Income", file_name, pay_date)
                deduction_record = process_chunk(deduction_chunk, raw_line, "Deduction", file_name, pay_date)
                
                if income_record: line_items.append(income_record)
                if deduction_record: line_items.append(deduction_record)
            else:
                # Fallback if split point is unclear but we suspect a merge
                line_items.append(process_chunk(parts, raw_line, "Income", file_name, pay_date))
        
        else:
            # Single-line logic (e.g., pure income or pure deduction)
            # Start by assuming Income, letting process_chunk refine the type if keywords are found.
            line_items.append(process_chunk(parts, raw_line, "Income", file_name, pay_date))

    # 4. Extract Leave Balances (logic remains the same)
    
    leave_balances = []
    leave_start = find_line_index(all_raw_lines, "LEAVE BALANCES")
    # ... (omitted leave balance logic for brevity, it is unchanged) ...
    if leave_start != -1:
        leave_regex = re.compile(r'(ANNUAL LEAVE|PERSONAL LEAVE|LSL|LONG SERVICE LEAVE)\s*.*?\s*([\d,]+\.\d{2}|[\d,]+)\s*(\d+)', re.IGNORECASE)
        for line in all_raw_lines[leave_start + 1:]:
            if "HRSharedServices@act.gov.au" in line or "Staff without access" in line: break
            match = leave_regex.search(line)
            if match:
                parts = line.split()
                if len(parts) >= 3:
                    leave_type = " ".join(parts[:2]).upper()
                    hours_raw = parts[-2]
                    leave_balances.append({
                        'FileName': file_name,
                        'PayDate': pay_date,
                        'LeaveType': leave_type,
                        'Hours': clean_money(hours_raw)
                    })
    
    # 5. Compile Results into DataFrames
    return {
        'Headers': pd.DataFrame([headers]),
        'LineItems': pd.DataFrame(line_items),
        'LeaveBalances': pd.DataFrame(leave_balances)
    }

# --- MAIN EXECUTION LOGIC (Remains the same) ---

def run_parser():
    # ... (omitted file finding and execution logic for brevity, it is unchanged) ...
    if not os.path.exists(OUTPUT_DIRECTORY):
        os.makedirs(OUTPUT_DIRECTORY)
        
    print(f"Scanning directory: {PAYSLIP_DIRECTORY}")

    all_headers = []
    all_line_items = []
    all_leave = []
    
    pdf_files = [os.path.join(PAYSLIP_DIRECTORY, f) for f in os.listdir(PAYSLIP_DIRECTORY) if f.lower().endswith('.pdf')]
    
    if not pdf_files:
        print("ERROR: No PDF files found in the specified directory.")
        return

    print(f"Found {len(pdf_files)} PDF files. Starting extraction...")
    
    for i, file_path in enumerate(pdf_files):
        file_name = os.path.basename(file_path)
        print(f"  Processing ({i+1}/{len(pdf_files)}): {file_name}")
        
        try:
            with open(file_path, 'rb') as f:
                pdf_content = f.read()
            
            results = parse_payslip(pdf_content, file_name)
            
            if 'Headers' in results and not results['Headers'].empty: all_headers.append(results['Headers'])
            if 'LineItems' in results and not results['LineItems'].empty: all_line_items.append(results['LineItems'])
            if 'LeaveBalances' in results and not results['LeaveBalances'].empty: all_leave.append(results['LeaveBalances'])

        except Exception as e:
            print(f"  CRITICAL ERROR processing {file_name}: {e}")
            continue

    final_headers_df = pd.concat(all_headers, ignore_index=True) if all_headers else pd.DataFrame()
    final_line_items_df = pd.concat(all_line_items, ignore_index=True) if all_line_items else pd.DataFrame()
    final_leave_df = pd.concat(all_leave, ignore_index=True) if all_leave else pd.DataFrame()

    if not final_headers_df.empty:
        final_headers_df.to_csv(os.path.join(OUTPUT_DIRECTORY, 'payslip_headers.csv'), index=False)
        print(f"\nSUCCESS: Exported {len(final_headers_df)} header records to payslip_headers.csv")
    
    if not final_line_items_df.empty:
        final_line_items_df.to_csv(os.path.join(OUTPUT_DIRECTORY, 'payslip_line_items.csv'), index=False)
        print(f"SUCCESS: Exported {len(final_line_items_df)} line item records to payslip_line_items.csv")
        
    if not final_leave_df.empty:
        final_leave_df.to_csv(os.path.join(OUTPUT_DIRECTORY, 'payslip_leave_balances.csv'), index=False)
        print(f"SUCCESS: Exported {len(final_leave_df)} leave balance records to payslip_leave_balances.csv")

if __name__ == "__main__":
    run_parser()