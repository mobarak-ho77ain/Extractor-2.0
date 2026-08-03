# Tally Extractor - User Guide / उपयोगकर्ता मार्गदर्शिका

Tally Extractor is a utility to automatically pull financial reports and bank ledgers from **TallyPrime** and convert them into beautifully formatted, ready-to-use Excel Workbooks.

---

## 1. Prerequisites (शुरुआती ज़रूरतें)

Before using the software, ensure:
1. **TallyPrime** is open and running on your computer.
2. A company is loaded/opened in TallyPrime.
3. **TallyPrime HTTP Server is enabled** (default port: `9000`).
   * *To verify:* Go to TallyPrime -> **F1: Help** -> **Settings** -> **Connectivity**. Ensure **Client/Server Configuration** shows "Localhost" and Port is `9000`.

---

## 2. Installation (इनस्टॉल कैसे करें)

1. Double-click the installer: [TallyExtractorSetup.exe](file:///d:/1.Plus%20One%20management/Daily%20Cash/release/TallyExtractorSetup.exe)
2. Follow the setup wizard instructions. It will install the application and create a shortcut on your desktop.
3. Once installation completes, launch **Tally Extractor** from your desktop.

---

## 3. Step-by-Step Usage (इस्तेमाल करने की स्टेप-बाय-स्टेप गाइड)

### Step 1: Check Connection (कनेक्शन चेक करें)
* Open the app. The top header shows the status:
  * 🟢 **Connected to TallyPrime on localhost:9000** (Ready to pull data).
  * 🔴 **Disconnected. Ensure TallyPrime is running...** (If disconnected, open TallyPrime, load a company, and click the **Refresh** button on the top-right).

### Step 2: Select Companies (कंपनियां चुनें)
* On the left sidebar under the **COMPANIES** section, you will see a list of loaded companies in Tally.
* Check the checkbox next to the companies you want to export. (You can select multiple companies).

### Step 3: Select Date Range (तारीख चुनें)
In the **DATE RANGE** dropdown, choose one of the options:
1. **Last 3 Fiscal Years to Today** (default: last 3 financial years up to current date).
2. **Last 3 Fiscal Years to Previous Month-End** (last 3 financial years up to the end of the previous month).
3. **Custom Date Range:** Select this to enter manual dates in `DD-MM-YYYY` format (e.g. `01-04-2025` to `31-03-2026`).

### Step 4: Configure Output Location (एक्सपोर्ट लोकेशन चुनें)
* Under **EXPORT OPTIONS**, the default export folder is set to `Documents\Tally Extractor\Exports`.
* Click **Browse** if you want to save the Excel reports to a different folder.

### Step 5: Choose Report Format (फ़ॉर्मेट टाइप चुनें)
* **Summary (Recommended):** Generates clean, high-level structural reports (TB, P&L, BS) which are easy to scan.
* **Fully Detailed:** Includes all nested sub-groups and itemized accounts down to ledger level.

### Step 6: Generate Reports (रिपोर्ट जनरेट करें)
* Click the large red **Generate Excel Reports** button on the top right.
* The app automatically switches to the **Logs** tab to show live progress.
* **Stop Option:** If you want to cancel the export at any time, click the **Stop** button. The app will safely finish writing the current company and stop the queue.

---

## 4. Understanding Excel Output (एक्सपोर्ट की हुई एक्सेल फाइल को समझें)

Each company's export creates a single workbook `.xlsx` file. It contains the following tabs:

1. **Trial Balance:** Complete hierarchical Trial Balance with Debit and Credit columns, formatted with custom fonts and currency values.
2. **Profit & Loss:** Month-by-month breakdown of Revenue, Direct/Indirect Expenses, and Net Profit.
3. **Balance Sheet:** Monthly balances for Capital, Liabilities, Fixed Assets, Current Assets, etc.
4. **Bank Ledgers:** Individual tabs for each bank account found under the 'Bank Accounts' group in Tally. It lists dates, particulars, transaction details, and Running Balance.

---

## 5. Troubleshooting (आम समस्याओं का समाधान)

#### Q1. App says "Disconnected" but Tally is open!
* Check F1: Help -> Settings -> Connectivity in Tally.
* Ensure "TallyPrime acts as" is set to **Both** or **Server**.
* Ensure the Port Number is `9000`. If it is different, go to **Default Settings** in Tally Extractor and update the Port to match Tally.

#### Q2. Error: "Excel file is locked/open"
* If the Excel file for a company is already open in MS Excel on your computer, the extractor cannot write to it.
* Close Excel and try exporting again. Alternatively, the app will automatically save with a timestamp suffix (e.g. `Company_Financial_Statements_20260623_163000.xlsx`) so you don't lose progress.

#### Q3. App hangs or freezes during export
* Large companies with thousands of bank vouchers might take 1-2 minutes to extract. Please wait until the logs show "Export Success". The UI is multi-threaded and will remain interactive.
