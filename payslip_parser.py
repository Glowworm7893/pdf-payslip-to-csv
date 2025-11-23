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

# --- CORE PARSING FUNCTION ---

def clean_money(text):
    """Removes $, commas, and returns a float."""
    if isinstance(text, str):
        # Remove common currency symbols and commas, then convert to float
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

def parse_payslip(pdf_file_content: bytes, file_name: str) -> Dict[str, pd.DataFrame]:
    """
    Parses a single PDF file (binary content) and extracts Headers, Line Items, and Leave Balances.
    """
    
    all_raw_lines = []
    
    # pdfplumber needs a file-like object
    try:
        with pdfplumber.open(io.BytesIO(pdf_file_content)) as pdf:
            page = pdf.pages[0]
            raw_text = page.extract_text(x_tolerance=1) # x_tolerance helps combine slightly misaligned text
            all_raw_lines = [
                line.strip() for line in raw_text.split('\n') 
                if line.strip() and not line.strip().isdigit() and not line.strip().startswith("P a g e")
            ]
    except Exception as e:
        print(f"  Error processing file {file_name} during extraction: {e}")
        return {}
    
    
    # 1. ROBUST DATE FINDER
    pay_date = None
    # Regex for DD/MM/YYYY with optional spaces and slashes (e.g., 23 / 10 / 2025)
    date_regex = re.compile(r'(\d{1,2})\s?/\s?(\d{1,2})\s?/\s?(\d{4})')
    
    for line in all_raw_lines[:10]:
        matches = date_regex.findall(line)
        if matches:
            pay_date_str = "/".join(matches[-1])
            try:
                # Convert to Australian date format DD/MM/YYYY
                pay_date = pd.to_datetime(pay_date_str, format='%d/%m/%Y').date()
            except ValueError:
                pay_date = pay_date_str # Fallback to string if parsing fails
    
    # 2. Extract Headers (Net Pay, Total Tax)
    headers = {
        'FileName': file_name,
        'PayDate': pay_date,
        'NetPay': 0.0,
        'TotalTax': 0.0
    }
    
    raw_text_single_string = " ".join(all_raw_lines)
    
    # Regex for common headers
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
    
    # Only process lines between PAYMENTS and LEAVE BALANCES
    active_lines = all_raw_lines[start_index + 1: end_index]
    
    # Regex to find money amounts
    money_regex = re.compile(r'(\$?[\d,]+\.\d{2})')

    for raw_line in active_lines:
        if not raw_line or "TOTAL" in raw_line.upper(): continue

        parts = raw_line.split()
        money_tokens = money_regex.findall(raw_line)
            
        # Skip if no money tokens or the line is too short to be meaningful
        if not money_tokens or len(raw_line) < 10:
            continue
            
        # Parse Logic
        current_amount_raw = money_tokens[-1]
        ytd_raw = money_tokens[0] if len(money_tokens) > 1 else None

        # Clean Description: remove all money tokens and common pay/tax words
        desc_parts = [
            p for p in parts 
            if not money_regex.match(p) 
            and p.upper() not in ["TAX", "DEDUCTION", "SUPERANNUATION", "TOTAL", "PAYMENTS", "TO"]
        ]
        description = " ".join(desc_parts).strip()
        
        # Determine Type (Heuristic)
        item_type = "Income"
        if any(term in raw_line.upper() for term in ["TAX", "DEDUCTION", "SUPERANNUATION", "HEALTH PBI", "SALPACK"]):
            item_type = "Deduction"
        
        # If the line contains date/time/rate data (Overtime detail), keep the raw line as the description
        if re.search(r'\d{1,2}/\d{1,2}/\d{4} @', raw_line):
            # This is the detailed line, ensure type is Income (for OT)
            item_type = "Income"
            
        line_items.append({
            'FileName': file_name,
            'PayDate': pay_date,
            'Type': item_type,
            'Description': description,
            'Amount': clean_money(current_amount_raw),
            'YTD_Raw': ytd_raw,
            'RawLine': raw_line
        })

    # 4. Extract Leave Balances
    
    leave_balances = []
    leave_start = find_line_index(all_raw_lines, "LEAVE BALANCES")
    
    if leave_start != -1:
        # Regex to find common leave types and balances (looking for two final numbers, the 2nd last is usually Hours)
        leave_regex = re.compile(r'(ANNUAL LEAVE|PERSONAL LEAVE|LSL|LONG SERVICE LEAVE)\s*.*?\s*([\d,]+\.\d{2}|[\d,]+)\s*(\d+)', re.IGNORECASE)
        
        for line in all_raw_lines[leave_start + 1:]:
            # Stop when hitting a known footer line
            if "HRSharedServices@act.gov.au" in line or "Staff without access" in line:
                break
                
            match = leave_regex.search(line)
            if match:
                parts = line.split()
                if len(parts) >= 3:
                    leave_type = " ".join(parts[:2]).upper()
                    # The number before the last number (Hours)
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

# --- MAIN EXECUTION LOGIC ---

def run_parser():
    
    # Create the output directory if it doesn't exist
    if not os.path.exists(OUTPUT_DIRECTORY):
        os.makedirs(OUTPUT_DIRECTORY)
        
    print(f"Scanning directory: {PAYSLIP_DIRECTORY}")

    all_headers = []
    all_line_items = []
    all_leave = []
    
    # Find all PDF files in the directory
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
            
            # Run the parser function
            results = parse_payslip(pdf_content, file_name)
            
            # Aggregate results
            if 'Headers' in results and not results['Headers'].empty:
                all_headers.append(results['Headers'])
            if 'LineItems' in results and not results['LineItems'].empty:
                all_line_items.append(results['LineItems'])
            if 'LeaveBalances' in results and not results['LeaveBalances'].empty:
                all_leave.append(results['LeaveBalances'])

        except Exception as e:
            print(f"  CRITICAL ERROR processing {file_name}: {e}")
            continue

    # Concatenate all lists of DataFrames
    final_headers_df = pd.concat(all_headers, ignore_index=True) if all_headers else pd.DataFrame()
    final_line_items_df = pd.concat(all_line_items, ignore_index=True) if all_line_items else pd.DataFrame()
    final_leave_df = pd.concat(all_leave, ignore_index=True) if all_leave else pd.DataFrame()

    # Export to CSV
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