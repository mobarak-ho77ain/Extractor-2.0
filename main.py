import os
import sys
import time
import datetime
from pathlib import Path
from typing import List, Tuple, Dict, Any, Optional

from backend.config import config
from backend.logger import logger
from backend.tally_client import TallyClient, clean_text, parse_tally_amount
from backend.report_builder import ReportBuilder, FinancialReportBuilder, get_complete_ledger_entries, parse_voucher_entry_amount
from backend.models import ReportConfig, FinancialStatementDataset

from backend.cli_interactor import (
    Colors, BACK_SIGNAL, parse_date, get_default_date_range,
    get_current_fy_start_year, get_indian_fy_start, CLIInteractor,
    get_prev_month_end_date_range
)
select_companies = CLIInteractor.select_companies
from backend.path_resolver import TallyPathResolver
from backend.session_manager import TallySessionManager

def find_tally_path() -> Optional[str]:
    if getattr(config, 'tally_path', ''):
        if os.path.exists(config.tally_path):
            return config.tally_path
    return TallyPathResolver.find_tally_path()

def launch_tally_prime(tally_path: str) -> bool:
    return TallySessionManager().launch_tally_prime(tally_path)


def _clean_group_name(name: str) -> str:
    if not name:
        return ""
    name_clean = name.strip()
    # Strip trailing colons that Tally appends to parent group names in XML (e.g. "Purchase Account (Shoe):::::::")
    name_clean = name_clean.rstrip(":")
    name_clean = name_clean.strip()
    for prefix in ["Add:", "Less:", "Add: ", "Less: ", "Add:  ", "Less:  "]:
        if name_clean.lower().startswith(prefix.lower()):
            name_clean = name_clean[len(prefix):].strip()
    return name_clean


def get_voucher_months(vouchers: List[Dict[str, Any]]) -> set:
    """Returns month labels that actually have vouchers in the selected period."""
    months = set()
    for voucher in vouchers or []:
        date_str = clean_text(voucher.get("DATE", "")).strip()
        if len(date_str) != 8 or not date_str.isdigit():
            continue
        try:
            voucher_date = datetime.datetime.strptime(date_str, "%Y%m%d").date()
        except ValueError:
            continue
        months.add(voucher_date.strftime("%b %Y"))
    return months



def group_ancestors(group_name: str, group_parent_map: Dict[str, str]) -> List[str]:
    ancestors = []
    current = group_name
    seen = set()
    while current and current.lower() not in seen:
        ancestors.append(current)
        seen.add(current.lower())
        current = group_parent_map.get(current.lower(), "")
    return ancestors


def is_descendant(name: str, item_type: str, group_parent_map: Dict[str, str], ledger_parent_map: Dict[str, str]) -> bool:
    """
    Returns True if the item of name `name` and type `item_type` is a descendant
    of a group with the same name.
    """
    name_lower = name.lower().strip()
    if item_type == "sub_account":
        parent = ledger_parent_map.get(name_lower, "")
    else:
        parent = group_parent_map.get(name_lower, "")
        
    if not parent:
        return False
        
    ancestors = group_ancestors(parent, group_parent_map)
    return any(a.lower().strip() == name_lower for a in ancestors)


def build_parent_set(group_parent_map: Dict[str, str], ledger_parent_map: Dict[str, str]) -> set:
    """Precompute set of all group/ledger parent names in lowercase for O(1) group_has_children lookups."""
    parents = set()
    for g_parent in group_parent_map.values():
        if g_parent:
            parents.add(g_parent.lower().strip())
    for l_name, l_parent in ledger_parent_map.items():
        if l_parent:
            p_lower = l_parent.lower().strip()
            if l_name.lower().strip() != p_lower:
                parents.add(p_lower)
    return parents


def group_has_children(
    name_lower: str,
    group_parent_map: Dict[str, str],
    ledger_parent_map: Dict[str, str],
    parent_set: Optional[set] = None
) -> bool:
    if parent_set is not None:
        return name_lower in parent_set
    for g_parent in group_parent_map.values():
        if g_parent and g_parent.lower().strip() == name_lower:
            return True
    for l_name, l_parent in ledger_parent_map.items():
        if l_parent and l_parent.lower().strip() == name_lower:
            if l_name != name_lower:
                return True
    return False


def deduplicate_and_aggregate_items(
    items: List[Dict[str, Any]],
    name_key: str,
    group_parent_map: Dict[str, str],
    ledger_parent_map: Dict[str, str],
    source_desc: str
) -> List[Dict[str, Any]]:
    if not items:
        return items

    parent_set = build_parent_set(group_parent_map, ledger_parent_map)

    # Group items by their lowercase name
    by_name = {}
    for item in items:
        name = item.get(name_key)
        if not name:
            continue
        name_clean = name.lower().strip()
        by_name.setdefault(name_clean, []).append(item)

    new_items = []
    seen = set()

    for item in items:
        name = item.get(name_key)
        if not name:
            continue
        name_clean = name.lower().strip()
        if name_clean in seen:
            continue
        seen.add(name_clean)

        group_list = by_name[name_clean]
        if len(group_list) == 1:
            new_items.append(group_list[0])
            continue

        types_found = [it.get("type", "unknown") for it in group_list]
        logger.warning(
            f"Duplicate records found for '{name}' in {source_desc}: "
            f"types={types_found}, items={group_list}"
        )
        print(f"  {Colors.WARNING}! Duplicate account '{name}' detected in {source_desc} (types: {types_found}). Aggregating/filtering.{Colors.ENDC}")

        # If the name exists as a ledger in Tally and the group has no children,
        # we treat it as a sub_account (ledger) instead of a group.
        # This ensures that leaf group/ledger name collisions are not treated as groups,
        # which would hide them from ledger-only reports.
        is_leaf_ledger = (name_clean in ledger_parent_map and 
                          not group_has_children(name_clean, group_parent_map, ledger_parent_map, parent_set=parent_set))
        
        if is_leaf_ledger:
            for it in group_list:
                it["type"] = "sub_account"

        # Distinguish between descendant items and non-descendant items.
        non_descendants = []
        for it in group_list:
            it_type = it.get("type", "sub_account")
            if not is_leaf_ledger and is_descendant(name, it_type, group_parent_map, ledger_parent_map):
                logger.info(f"Discarding descendant duplicate item: name='{name}', type='{it_type}' in {source_desc}")
            else:
                non_descendants.append(it)

        if not non_descendants:
            non_descendants = [group_list[0]]

        if len(non_descendants) == 1:
            new_items.append(non_descendants[0])
            continue

        has_group = any(it.get("type") == "group" for it in non_descendants)
        final_type = "group" if has_group else "sub_account"
        
        group_item = next((it for it in non_descendants if it.get("type") == "group"), non_descendants[0])
        final_item = dict(group_item)
        final_item["type"] = final_type

        is_tb = "Debit" in final_item or "Credit" in final_item
        if is_tb:
            # Trial Balance: sum Debit and Credit across all non-descendant entries
            # (safe because TB entries for the same name represent different ledgers in same group)
            total_dr = 0.0
            total_cr = 0.0
            for it in non_descendants:
                total_dr += float(it.get("Debit") or 0.0)
                total_cr += float(it.get("Credit") or 0.0)
            final_item["Debit"] = total_dr
            final_item["Credit"] = total_cr
        else:
            # P&L / Balance Sheet amounts:
            # - If a group-type entry exists, trust its amounts (it's the Tally rollup).
            # - If all entries are sub_account (ledger duplicates), use the first entry's
            #   amounts. Never sum sub_account + sub_account — that would double-count.
            if has_group:
                # final_item is already a copy of group_item — amounts are correct
                pass
            else:
                # All sub_account duplicates: pick the first non-descendant entry's values
                source = non_descendants[0]
                s_amt = source.get("sub_amt")
                m_amt = source.get("main_amt")
                if s_amt is not None:
                    final_item["sub_amt"] = float(s_amt)
                if m_amt is not None:
                    final_item["main_amt"] = float(m_amt)
                logger.warning(
                    f"Multiple sub_account entries for '{name}' in {source_desc}: "
                    f"using first entry (amt={s_amt}) to avoid double-counting."
                )

        new_items.append(final_item)

    return new_items


def classify_pl_group(parent_group: str, group_parent_map: Dict[str, str]) -> Optional[str]:
    ancestors = [g.lower() for g in group_ancestors(parent_group, group_parent_map)]
    income_roots = {"sales accounts", "direct incomes", "indirect incomes"}
    expense_roots = {"purchase accounts", "direct expenses", "indirect expenses"}
    if any(g in income_roots for g in ancestors):
        return "income"
    if any(g in expense_roots for g in ancestors):
        return "expense"
    return None


def get_root_primary_group(group_name: str, group_parent_map: Dict[str, str]) -> str:
    if not group_name:
        return ""
    curr = group_name.strip()
    visited = set()
    while curr and curr.lower() in group_parent_map and curr.lower() not in visited:
        visited.add(curr.lower())
        parent = group_parent_map[curr.lower()]
        if not parent or parent.strip().lower() in ["primary", ""]:
            break
        curr = parent.strip()
    return curr


def is_pl_group(root_group: str) -> bool:
    pl_primaries = {
        "sales accounts",
        "purchase accounts",
        "direct incomes",
        "direct income",
        "direct expenses",
        "direct expense",
        "indirect incomes",
        "indirect income",
        "indirect expenses",
        "indirect expense",
        "expenses (direct)",
        "income (direct)",
        "expenses (indirect)",
        "income (indirect)",
        "suspense a/c",
        "suspense account",
        "suspense"
    }
    rg = root_group.lower()
    if rg in pl_primaries:
        return True
    if any(kw in rg for kw in ["expense", "income", "sales", "purchase", "suspense"]):
        return True
    return False


def _find_insert_index(name_key: str, parent_name: str, report_items: List[Dict[str, Any]]) -> int:
    if not parent_name:
        return -1
    parent_idx = -1
    for idx, item in enumerate(report_items):
        if item.get(name_key, "").lower() == parent_name.lower() and item.get("type") == "group":
            parent_idx = idx
            break
    if parent_idx == -1:
        return -1
    parent_depth = report_items[parent_idx].get("depth", 0)
    insert_idx = parent_idx + 1
    while insert_idx < len(report_items):
        if report_items[insert_idx].get("depth", 0) <= parent_depth:
            break
        insert_idx += 1
    return insert_idx


def _create_report_item(name: str, is_group: bool, parent_name: str, name_key: str, is_tb: bool, report_items: List[Dict[str, Any]]) -> Dict[str, Any]:
    new_item = {
        name_key: name,
        "type": "group" if is_group else "sub_account",
        "depth": 0
    }
    if is_tb:
        new_item["Debit"] = 0.0
        new_item["Credit"] = 0.0
    else:
        new_item["sub_amt"] = 0.0
        new_item["main_amt"] = None
        if not is_group and parent_name:
            new_item["parent_group"] = parent_name
            
    if parent_name:
        for item in report_items:
            if item.get(name_key, "").lower() == parent_name.lower() and item.get("type") == "group":
                new_item["depth"] = item.get("depth", 0) + 1
                break
    return new_item


def ensure_item_in_report(name: str, is_group: bool, parent_name: str, report_items: List[Dict[str, Any]], group_parent_map: Dict[str, str], is_tb: bool = True, visited: Optional[set] = None):
    name_lower = name.lower().strip()
    if name_lower == "primary":
        return
    if visited is None:
        visited = set()
    name_key = "Particulars" if is_tb else "name"
    
    # We track (name_lower, is_group) in visited to avoid circular false positives 
    # when a ledger (sub_account) has the same name as its parent group.
    if (name_lower, is_group) in visited:
        logger.warning(
            f"Circular parent relationship detected for '{name}' (is_group={is_group}) during report building. "
            f"Skipping recursive parent insertion to prevent infinite loop."
        )
        return
    visited.add((name_lower, is_group))
    
    for item in report_items:
        if item.get(name_key, "").lower() == name_lower:
            if is_group:
                item["type"] = "group"
            return
            
    if parent_name:
        parent_parent = group_parent_map.get(parent_name.lower().strip(), "")
        ensure_item_in_report(parent_name, is_group=True, parent_name=parent_parent, report_items=report_items, group_parent_map=group_parent_map, is_tb=is_tb, visited=visited)
        
    insert_idx = _find_insert_index(name_key, parent_name, report_items)
    new_item = _create_report_item(name, is_group, parent_name, name_key, is_tb, report_items)
                
    if insert_idx != -1:
        report_items.insert(insert_idx, new_item)
    else:
        report_items.append(new_item)


def _get_parent_and_type(name: str, is_tb: bool, item: Dict[str, Any], group_names: set, group_parent: Dict[str, str], ledger_parent: Dict[str, str], seen_names: set) -> Tuple[str, str]:
    name_clean = _clean_group_name(name)
    name_lower = name_clean.lower().strip()
    is_grp = name_lower in group_names
    
    # If the name exists as both a group and a ledger in Tally, use the parent_group
    # attribute from the XML to disambiguate the item's type.
    if is_grp and name_lower in ledger_parent:
        xml_parent = _clean_group_name(item.get("parent_group", "")).lower().strip()
        ledger_expected_parent = ledger_parent[name_lower].lower().strip()
        if xml_parent:
            group_expected_parent = group_parent.get(name_lower, "").lower().strip()
            if group_expected_parent != ledger_expected_parent:
                if xml_parent == ledger_expected_parent:
                    is_grp = False
            else:
                # If they have the exact same parent, fall back to sequential seen_names logic
                if name_lower in seen_names:
                    is_grp = False
        else:
            # Fallback for Trial Balance (or if xml_parent is empty):
            # Since parent_group is not available, the first occurrence in sequential
            # XML is the group, and subsequent occurrences are the ledger.
            if name_lower in seen_names:
                is_grp = False
            
    item_type = "group" if is_grp else "sub_account"
    parent = group_parent.get(name_lower, "") if is_grp else ledger_parent.get(name_lower, "")
    if not is_grp and not parent and not is_tb:
        parent = item.get("parent_group", "")
    return parent, item_type


def _calculate_depth(parent: str, group_parent: Dict[str, str]) -> int:
    if not parent or parent.lower() == "primary":
        return 0
    depth = 1
    curr = parent.lower()
    visited = set()
    while curr and curr in group_parent and curr not in visited:
        visited.add(curr)
        next_parent = group_parent[curr].lower()
        if next_parent == "primary":
            break
        curr = next_parent
        depth += 1
    return depth


def enrich_report_items(items: List[Dict[str, Any]], groups: List[Dict[str, Any]], ledgers: List[Dict[str, Any]], is_tb: bool = False) -> List[Dict[str, Any]]:
    """Enrich Trial Balance, Balance Sheet, or P&L items with hierarchical type and depth."""
    if not items:
        return items
    group_names = {clean_text(g.get("NAME")).lower() for g in groups if g.get("NAME")}
    group_parent = {
        clean_text(g.get("NAME")).lower(): clean_text(g.get("PARENT"))
        for g in groups
        if g.get("NAME")
    }
    ledger_parent = {
        clean_text(l.get("NAME")).lower(): clean_text(l.get("PARENT"))
        for l in ledgers
        if l.get("NAME")
    }
    
    if "opening stock" not in ledger_parent:
        stock_parent = "Stock-in-hand"
        has_stock_grp = any(clean_text(g.get("NAME")).lower() == "stock-in-hand" for g in groups)
        if not has_stock_grp:
            stock_parent = "Current Assets"
        ledger_parent["opening stock"] = stock_parent
    
    seen_names = set()
    for item in items:
        name = item.get("Particulars") if is_tb else item.get("name")
        if not name:
            continue
        
        parent, item_type = _get_parent_and_type(name, is_tb, item, group_names, group_parent, ledger_parent, seen_names)
        depth = _calculate_depth(parent, group_parent)
            
        item["type"] = item_type
        item["depth"] = depth
        if not is_tb and item_type == "sub_account" and parent:
            item["parent_group"] = parent
            
        seen_names.add(name.lower().strip())
                
    return items


def get_pl_category(parent_group: str, group_parent_map: Dict[str, str]) -> Optional[str]:
    if not parent_group:
        return None
    ancestors = [g.lower() for g in group_ancestors(parent_group, group_parent_map)]
    categories = {
        "sales accounts": "Sales Accounts",
        "direct incomes": "Direct Incomes",
        "direct income": "Direct Incomes",
        "purchase accounts": "Purchase Accounts",
        "direct expenses": "Direct Expenses",
        "direct expense": "Direct Expenses",
        "indirect incomes": "Indirect Incomes",
        "indirect income": "Indirect Incomes",
        "indirect expenses": "Indirect Expenses",
        "indirect expense": "Indirect Expenses",
        "suspense a/c": "Indirect Expenses",
        "suspense account": "Indirect Expenses",
        "suspense": "Indirect Expenses"
    }
    for g in ancestors:
        if g in categories:
            return categories[g]
    return None


def normalize_pl_item_signs(items: List[Dict[str, Any]], groups: List[Dict[str, Any]]):
    """Normalize P&L items so expenses and incomes are represented as positive values in the Excel sheet."""
    group_parent_map = {
        _clean_group_name(clean_text(g.get("NAME"))).lower(): clean_text(g.get("PARENT"))
        for g in groups
        if clean_text(g.get("NAME"))
    }
    
    def get_category_name(name: str, parent_group: Optional[str] = None) -> str:
        # Start from own name, then override with parent_group if provided
        own_name = _clean_group_name(name).lower().strip()
        
        if parent_group:
            pg_clean = _clean_group_name(parent_group).lower().strip()
            # ancestors: own name + the parent_group itself (in case parent IS the expense category)
            ancestors = [own_name, pg_clean]
            curr = pg_clean
        else:
            ancestors = [own_name]
            curr = own_name
        
        visited = set()
        while curr and curr not in visited:
            cleaned_curr = _clean_group_name(curr).lower().strip()
            visited.add(curr)
            visited.add(cleaned_curr)
            
            parent = group_parent_map.get(cleaned_curr)
            if not parent:
                parent = group_parent_map.get(curr)
            
            if parent:
                curr = _clean_group_name(clean_text(parent)).lower().strip()
                if curr not in ("primary", ""):
                    ancestors.append(curr)
                else:
                    curr = ""
            else:
                curr = ""
            
        expense_cats = {
            "purchase accounts", "add: purchase accounts",
            "purchase account (shoe)", "purchase account (leather)",  # company-specific variants
            "direct expenses", "direct expense", "expenses (direct)", "expenses direct", "expense direct",
            "indirect expenses", "indirect expense", "expenses (indirect)", "expenses indirect", "expense indirect",
            "opening stock", "closing stock", "less: closing stock",
            "cost of sales", "cost of sales :", "cost of sales ::",
            "suspense a/c", "suspense account", "suspense"
        }
        for g in ancestors:
            if g in expense_cats:
                return "expense"
            # Also check if any ancestor starts with known expense root prefixes
            if any(g.startswith(prefix) for prefix in ("purchase account", "direct expense", "indirect expense")):
                return "expense"
        return "income"

    for item in items:
        name_lower = item["name"].lower().strip()
        # Stock (Opening and Closing) should always be positive in the Excel representation
        if name_lower in ["opening stock", "closing stock", "less: closing stock", "closing stock-income side"]:
            if item.get("sub_amt") is not None:
                item["sub_amt"] = abs(item["sub_amt"])
            if item.get("main_amt") is not None:
                item["main_amt"] = abs(item["main_amt"])
            continue

        cat_type = get_category_name(item["name"], item.get("parent_group"))
        if cat_type == "expense":
            if item.get("sub_amt") is not None:
                item["sub_amt"] = -item["sub_amt"]
            if item.get("main_amt") is not None:
                item["main_amt"] = -item["main_amt"]


def ensure_standard_bs_groups(bs_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Ensure standard primary Balance Sheet groups are present in bs_list.
    Note: Suspense A/c is intentionally excluded from BS — it belongs in P&L (Indirect Expenses).
    """
    standard_groups = [
        "Capital Account",
        "Loans (Liability)",
        "Current Liabilities",
        "Branch / Divisions",
        "Profit & Loss A/c",
        "Fixed Assets",
        "Investments",
        "Current Assets",
        "Misc. Expenses (ASSET)"
    ]
    
    grouped_items = {}
    current_top_group = None
    unclassified = []
    
    for item in bs_list:
        name = item.get("name")
        depth = item.get("depth", 0)
        item_type = item.get("type", "group")
        
        if depth == 0:
            current_top_group = name.strip()
            grouped_items[current_top_group.lower()] = [item]
        else:
            if current_top_group is not None:
                grouped_items[current_top_group.lower()].append(item)
            else:
                unclassified.append(item)
                
    new_bs_list = []
    new_bs_list.extend(unclassified)
    
    seen_standard = set()
    for g_name in standard_groups:
        g_key = g_name.lower()
        seen_standard.add(g_key)
        if g_key in grouped_items:
            new_bs_list.extend(grouped_items[g_key])
        else:
            new_bs_list.append({
                "type": "group",
                "name": g_name,
                "sub_amt": None,
                "main_amt": None,
                "depth": 0
            })
            
    for g_key, items in grouped_items.items():
        if g_key not in seen_standard:
            new_bs_list.extend(items)
            
    return new_bs_list


def _map_ledger_categories(ledger_parent: Dict[str, str], group_parent_map: Dict[str, str]) -> Dict[str, str]:
    ledger_category = {}
    for name, parent in ledger_parent.items():
        cat = get_pl_category(parent, group_parent_map)
        if cat:
            ledger_category[name] = cat
    return ledger_category


def _accumulate_voucher_balances(vouchers: List[Dict[str, Any]], ledger_category: Dict[str, str], months: List[str]) -> Dict[str, Dict[str, float]]:
    month_set = set(months)
    ledger_month_values = {name: {month: 0.0 for month in months} for name in ledger_category}
    for voucher in vouchers or []:
        date_str = clean_text(voucher.get("DATE", ""))
        if len(date_str) != 8 or not date_str.isdigit():
            continue
        try:
            voucher_date = datetime.datetime.strptime(date_str, "%Y%m%d").date()
        except ValueError:
            continue
        month_name = voucher_date.strftime("%b %Y")
        if month_name not in month_set:
            continue
        for entry in get_complete_ledger_entries(voucher):
            ledger_name = clean_text(entry.get("LEDGERNAME", ""))
            cat = ledger_category.get(ledger_name)
            if not cat:
                continue
            amount = parse_voucher_entry_amount(entry)
            is_income = cat in ("Sales Accounts", "Direct Incomes", "Indirect Incomes")
            display_amount = -amount if is_income else amount
            ledger_month_values[ledger_name][month_name] += display_amount
    return ledger_month_values


def _construct_pl_structure(ledger_category: Dict[str, str], ledger_month_values: Dict[str, Dict[str, float]], months: List[str]) -> Tuple[List[Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    grouped_ledgers = {}
    for ledger_name, month_values in ledger_month_values.items():
        if not any(abs(v) > 0.01 for v in month_values.values()):
            continue
        cat = ledger_category[ledger_name]
        grouped_ledgers.setdefault(cat, []).append(ledger_name)

    CATEGORIES_ORDER = [
        "Sales Accounts",
        "Direct Incomes",
        "Purchase Accounts",
        "Direct Expenses",
        "Indirect Incomes",
        "Indirect Expenses"
    ]

    pl_master = []
    pl_monthly = {month: [] for month in months}
    
    for cat in CATEGORIES_ORDER:
        if cat not in grouped_ledgers:
            continue
        ledgers_in_group = sorted(grouped_ledgers[cat])
        pl_master.append({"type": "group", "name": cat, "sub_amt": None, "main_amt": 0.0})
        for ledger_name in ledgers_in_group:
            pl_master.append({
                "type": "sub_account",
                "parent_group": cat,
                "name": ledger_name,
                "sub_amt": 0.0,
                "main_amt": None,
            })

        for month in months:
            group_total = sum(ledger_month_values[ledger_name][month] for ledger_name in ledgers_in_group)
            pl_monthly[month].append({
                "type": "group",
                "name": cat,
                "sub_amt": None,
                "main_amt": group_total if abs(group_total) > 0.01 else None,
            })
            for ledger_name in ledgers_in_group:
                value = ledger_month_values[ledger_name][month]
                pl_monthly[month].append({
                    "type": "sub_account",
                    "parent_group": cat,
                    "name": ledger_name,
                    "sub_amt": value if abs(value) > 0.01 else None,
                    "main_amt": None,
                })

    return pl_master, pl_monthly


def build_pl_from_vouchers(groups: List[Dict[str, Any]], ledgers: List[Dict[str, Any]], vouchers: List[Dict[str, Any]], months: List[str]) -> Tuple[List[Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    """Build P&L rows from voucher ledger entries, matching the Tally XML extractor."""
    group_parent_map = {
        clean_text(g.get("NAME")).lower(): clean_text(g.get("PARENT"))
        for g in groups
        if clean_text(g.get("NAME"))
    }
    ledger_parent = {
        clean_text(l.get("NAME")): clean_text(l.get("PARENT"))
        for l in ledgers
        if clean_text(l.get("NAME"))
    }
    ledger_category = _map_ledger_categories(ledger_parent, group_parent_map)
    ledger_month_values = _accumulate_voucher_balances(vouchers, ledger_category, months)
    return _construct_pl_structure(ledger_category, ledger_month_values, months)


def get_months_in_range(start_date: datetime.date, end_date: datetime.date) -> List[Tuple[str, datetime.date, datetime.date]]:
    """Returns a list of tuples (month_name, month_start, month_end) in chronological order."""
    months = []
    curr = start_date
    while curr <= end_date:
        month_name = curr.strftime("%b %Y")
        m_start = datetime.date(curr.year, curr.month, 1)
            
        if curr.month == 12:
            next_month = datetime.date(curr.year + 1, 1, 1)
        else:
            next_month = datetime.date(curr.year, curr.month + 1, 1)
        m_end = next_month - datetime.timedelta(days=1)
        
        if m_end > end_date:
            m_end = end_date
            
        months.append((month_name, m_start, m_end))
        curr = next_month
    return months


def get_fy_start_for_date(d: datetime.date) -> datetime.date:
    """Returns the Indian FY start date (1-Apr) for the given date."""
    if d.month >= 4:
        return datetime.date(d.year, 4, 1)
    else:
        return datetime.date(d.year - 1, 4, 1)


def insert_bs_difference(bs_list: List[Dict[str, Any]], diff_val: float) -> List[Dict[str, Any]]:
    if abs(diff_val) <= 0.01:
        return bs_list
    diff_item = {
        "type": "sub_account",
        "name": "Difference in Opening Balances",
        "sub_amt": abs(diff_val),
        "main_amt": None,
        "depth": 1
    }
    if diff_val > 0:
        idx_to_insert = -1
        for idx, item in enumerate(bs_list):
            if item["name"].lower() in ("profit & loss a/c", "profit & loss"):
                idx_to_insert = idx + 1
                break
        if idx_to_insert == -1:
            for idx, item in enumerate(bs_list):
                if item["name"].lower() in ("fixed assets", "investments", "current assets"):
                    idx_to_insert = idx
                    break
        if idx_to_insert != -1:
            bs_list.insert(idx_to_insert, diff_item)
        else:
            bs_list.append(diff_item)
    else:
        bs_list.append(diff_item)
    return bs_list


def _process_single_company(
    idx: int,
    company: str,
    client: TallyClient,
    start_date: datetime.date,
    end_date: datetime.date,
    output_path: str,
    is_detailed: bool,
    total_companies: int
) -> int:
    comp_start_time = time.time()
    
    # 1. Fetch bank ledgers
    logger.info(f"Fetching bank ledgers for {company}...")
    bank_ledgers = client.get_bank_ledgers(company, start_date, end_date)
    vouchers = []
    
    if not bank_ledgers:
        print(f"  {Colors.WARNING}* No bank accounts (group 'Bank Accounts') found in Tally for this company. Skipping bank tabs.{Colors.ENDC}")
        logger.warning(f"No bank ledgers found for {company}. Skipping bank tabs.")
    else:
        print(f"  * Found {len(bank_ledgers)} bank ledgers.")

    # 2. Fetch vouchers once for bank tabs and to detect blank months.
    logger.info(f"Fetching vouchers for {company}...")
    vouchers = client.get_vouchers(company, start_date, end_date)
    voucher_months = get_voucher_months(vouchers)
    print(f"  * Fetched {len(vouchers)} vouchers for the period.")
    
    # 3. Fetch and Build Financial Statements (TB, P&L, BS)
    print(f"  * Fetching financial statements (Trial Balance, P&L, Balance Sheet)...")
    logger.info(f"Fetching financial statements for {company}...")
    
    # 3a. Fetch master templates for the full period
    logger.info("Fetching master financial statement templates...")
    tb_master_xml = client.get_financial_report_raw(company, "Trial Balance", start_date, end_date, is_detailed=is_detailed)
    bs_master_xml = client.get_financial_report_raw(company, "Balance Sheet", start_date, end_date, is_detailed=is_detailed)
    groups = client.get_groups(company)
    ledgers = client.get_ledgers(company, start_date, end_date)
    
    group_parent_map = {
        clean_text(g.get("NAME")).lower(): clean_text(g.get("PARENT"))
        for g in groups
        if clean_text(g.get("NAME"))
    }
    ledger_parent = {
        clean_text(l.get("NAME")).lower(): clean_text(l.get("PARENT"))
        for l in ledgers
        if l.get("NAME")
    }

    # 3b. Parse master templates and enrich them with hierarchy
    tb_master = enrich_report_items(client.parse_trial_balance(tb_master_xml), groups, ledgers, is_tb=True)
    tb_master = deduplicate_and_aggregate_items(tb_master, "Particulars", group_parent_map, ledger_parent, "Trial Balance Master Raw")
    
    # Ensure Profit & Loss A/c is present in tb_master so it's not skipped in output
    has_pl_ledger = any(item.get("Particulars", "").lower() in ("profit & loss a/c", "profit & loss") for item in tb_master)
    if not has_pl_ledger:
        tb_master.append({
            "Particulars": "Profit & Loss A/c",
            "Debit": 0.0,
            "Credit": 0.0,
            "type": "sub_account",
            "depth": 0
        })

    bs_master = enrich_report_items(client.parse_hierarchical_report(bs_master_xml, is_pl=False), groups, ledgers, is_tb=False)
    bs_master = deduplicate_and_aggregate_items(bs_master, "name", group_parent_map, ledger_parent, "Balance Sheet Master Raw")

    # Merge all groups and ledgers into tb_master
    for l in ledgers:
        ensure_item_in_report(l["NAME"], is_group=False, parent_name=l["PARENT"], report_items=tb_master, group_parent_map=group_parent_map, is_tb=True)
    for g in groups:
        ensure_item_in_report(g["NAME"], is_group=True, parent_name=g["PARENT"], report_items=tb_master, group_parent_map=group_parent_map, is_tb=True)

    # Merge Balance Sheet groups/ledgers into bs_master
    for l in ledgers:
        parent_group = l["PARENT"]
        if parent_group:
            root_group = get_root_primary_group(parent_group, group_parent_map)
            if not is_pl_group(root_group):
                ensure_item_in_report(l["NAME"], is_group=False, parent_name=parent_group, report_items=bs_master, group_parent_map=group_parent_map, is_tb=False)
    for g in groups:
        parent_group = g["PARENT"]
        root_group = get_root_primary_group(g["NAME"], group_parent_map)
        if not is_pl_group(root_group):
            ensure_item_in_report(g["NAME"], is_group=True, parent_name=parent_group, report_items=bs_master, group_parent_map=group_parent_map, is_tb=False)

    bs_master = ensure_standard_bs_groups(bs_master)

    # Calculate opening balance difference
    total_op_dr = 0.0
    total_op_cr = 0.0
    for l in ledgers:
        op_bal_str = l.get("OPENINGBALANCE")
        is_deemed = l.get("ISDEEMEDPOSITIVE")
        val = parse_tally_amount(op_bal_str, is_deemed)
        if val > 0:
            total_op_dr += val
        else:
            total_op_cr += abs(val)
    op_diff = total_op_dr - total_op_cr

    if abs(op_diff) > 0.01:
        tb_master.append({
            "Particulars": "Difference in Opening Balances",
            "Debit": abs(op_diff) if op_diff < 0 else 0.0,
            "Credit": op_diff if op_diff > 0 else 0.0,
            "type": "sub_account",
            "depth": 1
        })
        bs_master = insert_bs_difference(bs_master, op_diff)
    
    # 3c. Slice date range into chronological months
    months_info = get_months_in_range(start_date, end_date)
    months = [m[0] for m in months_info]
    
    # Fetch master Profit & Loss directly from Tally
    pl_master_xml = client.get_financial_report_raw(company, "Profit and Loss", start_date, end_date, is_detailed=is_detailed)
    pl_master = enrich_report_items(client.parse_hierarchical_report(pl_master_xml, is_pl=True), groups, ledgers, is_tb=False)
    pl_master = deduplicate_and_aggregate_items(pl_master, "name", group_parent_map, ledger_parent, "Profit & Loss Master Raw")
    
    # Merge P&L groups/ledgers into pl_master
    for l in ledgers:
        parent_group = l["PARENT"]
        if parent_group:
            root_group = get_root_primary_group(parent_group, group_parent_map)
            if is_pl_group(root_group):
                ensure_item_in_report(l["NAME"], is_group=False, parent_name=parent_group, report_items=pl_master, group_parent_map=group_parent_map, is_tb=False)
    for g in groups:
        parent_group = g["PARENT"]
        root_group = get_root_primary_group(g["NAME"], group_parent_map)
        if is_pl_group(root_group):
            ensure_item_in_report(g["NAME"], is_group=True, parent_name=parent_group, report_items=pl_master, group_parent_map=group_parent_map, is_tb=False)
    
    normalize_pl_item_signs(pl_master, groups)
    
    pl_monthly = {}
    tb_monthly = {}
    bs_monthly = {}
    
    last_tb = []
    last_bs = []
    last_fy_start = None
    last_pl_cumulative = {}  # Tracks cumulative P&L per ledger for delta calculation

    # Pre-populate baseline cumulative P&L and Trial Balance if the requested period starts mid-FY (e.g. Sep-23)
    if months_info:
        first_month_name, first_m_start, first_m_end = months_info[0]
        first_fy_start = get_fy_start_for_date(first_m_end)
        if first_m_start > first_fy_start:
            prior_end = first_m_start - datetime.timedelta(days=1)
            logger.info(f"Initializing baseline cumulative P&L and TB prior to {first_month_name}: {first_fy_start} to {prior_end}")
            try:
                # 1. Baseline P&L
                pl_prior_xml = client.get_financial_report_raw(company, "Profit and Loss", first_fy_start, prior_end, is_detailed=is_detailed)
                pl_prior_cumulative = enrich_report_items(client.parse_hierarchical_report(pl_prior_xml, is_pl=True), groups, ledgers, is_tb=False)
                pl_prior_cumulative = deduplicate_and_aggregate_items(pl_prior_cumulative, "name", group_parent_map, ledger_parent, f"Profit & Loss Prior Baseline")
                for item in pl_prior_cumulative:
                    item_name = item.get("name", "")
                    last_pl_cumulative[item_name] = {
                        "Debit": item.get("Debit") or 0.0,
                        "Credit": item.get("Credit") or 0.0,
                        "sub_amt": item.get("sub_amt"),
                        "main_amt": item.get("main_amt"),
                    }

                # 2. Baseline TB (for fallback accounts like Tour & Travel)
                tb_prior_xml = client.get_financial_report_raw(company, "Trial Balance", first_fy_start, prior_end, is_detailed=is_detailed)
                tb_prior_data = enrich_report_items(client.parse_trial_balance(tb_prior_xml), groups, ledgers, is_tb=True)
                tb_prior_data = deduplicate_and_aggregate_items(tb_prior_data, "Particulars", group_parent_map, ledger_parent, "Trial Balance Prior Baseline")

                if is_detailed:
                    prior_ledgers = client.get_ledgers(company, first_fy_start, prior_end)
                    prior_balances = {}
                    for l in prior_ledgers:
                        name = l["NAME"]
                        val = parse_tally_amount(l.get("CLOSINGBALANCE"), l.get("ISDEEMEDPOSITIVE"))
                        prior_balances[name.lower().strip()] = val

                    updated_parts = set()
                    for item in tb_prior_data:
                        name_clean = item["Particulars"].lower().strip()
                        if name_clean in prior_balances:
                            val = prior_balances[name_clean]
                            item["Debit"] = val if val > 0 else 0.0
                            item["Credit"] = -val if val < 0 else 0.0
                            updated_parts.add(name_clean)

                    for l in prior_ledgers:
                        name = l["NAME"]
                        name_clean = name.lower().strip()
                        if name_clean not in updated_parts:
                            val = prior_balances[name_clean]
                            if abs(val) > 0.001:
                                tb_prior_data.append({
                                    "Particulars": name,
                                    "Debit": val if val > 0 else 0.0,
                                    "Credit": -val if val < 0 else 0.0,
                                    "type": "sub_account",
                                    "depth": 1
                                })

                tb_monthly["__prior_baseline__"] = tb_prior_data
            except Exception as e:
                logger.error(f"Error fetching baseline cumulative P&L/TB prior to {first_month_name}: {e}")

    # 3d. Fetch and parse reports month-by-month
    for month_name, m_start, m_end in months_info:
        fy_start = get_fy_start_for_date(m_end)
        
        if last_fy_start is not None and fy_start != last_fy_start:
            logger.info(f"New Financial Year boundary reached at {month_name}. Filtering out nominal accounts from carry-forward Trial Balance.")
            if last_tb:
                filtered_last_tb = []
                for item in last_tb:
                    name = item.get("Particulars", "")
                    name_lower = name.lower().strip()
                    is_grp = item.get("type") == "group"
                    parent = group_parent_map.get(name_lower, "") if is_grp else ledger_parent.get(name_lower, "")
                    
                    if is_grp:
                        root_grp = get_root_primary_group(name, group_parent_map)
                    else:
                        root_grp = get_root_primary_group(parent, group_parent_map)
                        
                    if not is_pl_group(root_grp):
                        filtered_last_tb.append(item)
                last_tb = filtered_last_tb
            last_fy_start = fy_start
        elif last_fy_start is None:
            last_fy_start = fy_start
        
        has_vouchers = month_name in voucher_months
        
        if has_vouchers:
            print(f"  * Fetching month: {month_name} (FY start: {fy_start.strftime('%d-%b-%Y')} to {m_end.strftime('%d-%b-%Y')})...")
            logger.info(f"Fetching monthly TB/BS for {month_name}: SVFROMDATE={fy_start} SVTODATE={m_end}")
            
            tb_m_xml = client.get_financial_report_raw(company, "Trial Balance", fy_start, m_end, is_detailed=is_detailed)
            bs_m_xml = client.get_financial_report_raw(company, "Balance Sheet", fy_start, m_end, is_detailed=is_detailed)
            
            tb_data = enrich_report_items(client.parse_trial_balance(tb_m_xml), groups, ledgers, is_tb=True)
            tb_data = deduplicate_and_aggregate_items(tb_data, "Particulars", group_parent_map, ledger_parent, f"Trial Balance {month_name} Raw")
            
            if is_detailed:
                m_ledgers = client.get_ledgers(company, fy_start, m_end)
                ledger_balances = {}
                for l in m_ledgers:
                    name = l["NAME"]
                    val = parse_tally_amount(l.get("CLOSINGBALANCE"), l.get("ISDEEMEDPOSITIVE"))
                    ledger_balances[name.lower().strip()] = val

                updated_particulars = set()
                for item in tb_data:
                    name_clean = item["Particulars"].lower().strip()
                    if name_clean in ledger_balances:
                        val = ledger_balances[name_clean]
                        item["Debit"] = val if val > 0 else 0.0
                        item["Credit"] = -val if val < 0 else 0.0
                        updated_particulars.add(name_clean)

                for l in m_ledgers:
                    name = l["NAME"]
                    name_clean = name.lower().strip()
                    if name_clean not in updated_particulars:
                        val = ledger_balances[name_clean]
                        if abs(val) > 0.001:
                            tb_data.append({
                                "Particulars": name,
                                "Debit": val if val > 0 else 0.0,
                                "Credit": -val if val < 0 else 0.0,
                                "type": "sub_account",
                                "depth": 1
                            })
            
            bs_data = enrich_report_items(client.parse_hierarchical_report(bs_m_xml, is_pl=False), groups, ledgers, is_tb=False)
            bs_data = deduplicate_and_aggregate_items(bs_data, "name", group_parent_map, ledger_parent, f"Balance Sheet {month_name} Raw")
            
            if tb_data:
                if abs(op_diff) > 0.01:
                    tb_data.append({
                        "Particulars": "Difference in Opening Balances",
                        "Debit": abs(op_diff) if op_diff < 0 else 0.0,
                        "Credit": op_diff if op_diff > 0 else 0.0,
                        "type": "sub_account",
                        "depth": 1
                    })
                last_tb = tb_data
            else:
                tb_data = last_tb[:]
                
            if bs_data:
                bs_data = insert_bs_difference(bs_data, op_diff)
                last_bs = bs_data
            else:
                bs_data = last_bs[:]
                
            tb_monthly[month_name] = tb_data
            bs_monthly[month_name] = bs_data
            
            # P&L FIX: Tally always returns cumulative P&L from FY start, ignoring SVFROMDATE.
            # We fetch cumulative-to-month-end, then subtract previous month cumulative to get month-only amounts.
            # IMPORTANT: _get_pl_monthly_value in report_builder.py reads 'sub_amt'/'main_amt' keys (not Debit/Credit),
            # so the delta must be applied to sub_amt/main_amt as well.
            logger.info(f"Fetching cumulative P&L for {month_name}: SVFROMDATE={fy_start} SVTODATE={m_end}")
            pl_m_xml = client.get_financial_report_raw(company, "Profit and Loss", fy_start, m_end, is_detailed=is_detailed)
            pl_data_cumulative = enrich_report_items(client.parse_hierarchical_report(pl_m_xml, is_pl=True), groups, ledgers, is_tb=False)
            pl_data_cumulative = deduplicate_and_aggregate_items(pl_data_cumulative, "name", group_parent_map, ledger_parent, f"Profit & Loss {month_name} Cumulative")

            # Build a lookup of cumulative values for this month (track all amount keys)
            current_cumulative = {}
            for item in pl_data_cumulative:
                item_name = item.get("name", "")
                current_cumulative[item_name] = {
                    "Debit": item.get("Debit") or 0.0,
                    "Credit": item.get("Credit") or 0.0,
                    "sub_amt": item.get("sub_amt"),    # may be None for group rows
                    "main_amt": item.get("main_amt"),  # may be None for sub_account rows
                }

            # Reset cumulative tracker at each FY boundary (e.g. new Apr)
            if last_fy_start is not None and fy_start != last_fy_start:
                last_pl_cumulative = {}

            # Subtract previous month cumulative to isolate this month's amounts
            pl_data = []
            for item in pl_data_cumulative:
                item_name = item.get("name", "")
                prev = last_pl_cumulative.get(item_name, {"Debit": 0.0, "Credit": 0.0, "sub_amt": None, "main_amt": None})

                month_item = dict(item)

                # Delta for Debit/Credit
                month_item["Debit"] = (item.get("Debit") or 0.0) - (prev.get("Debit") or 0.0)
                month_item["Credit"] = (item.get("Credit") or 0.0) - (prev.get("Credit") or 0.0)

                curr_sub = item.get("sub_amt")
                curr_main = item.get("main_amt")
                prev_sub = prev.get("sub_amt")
                prev_main = prev.get("main_amt")

                # Stock accounts are point-in-time snapshot balances, NOT cumulative P&L movements.
                # Do NOT subtract previous month cumulative for stock items.
                item_name_lower = item_name.lower().strip()
                is_stock_item = (
                    item_name_lower in ["opening stock", "closing stock", "less: closing stock", "stock-in-hand"]
                    or "closing stock" in item_name_lower
                    or "opening stock" in item_name_lower
                )

                if is_stock_item:
                    month_item["sub_amt"] = curr_sub
                    month_item["main_amt"] = curr_main
                else:
                    # Delta for sub_amt (used by _get_pl_monthly_value → report display)
                    if curr_sub is not None:
                        month_item["sub_amt"] = curr_sub - (prev_sub or 0.0)
                    else:
                        month_item["sub_amt"] = None

                    # Delta for main_amt (used for group-level totals)
                    if curr_main is not None:
                        month_item["main_amt"] = curr_main - (prev_main or 0.0)
                    else:
                        month_item["main_amt"] = None

                pl_data.append(month_item)

            last_pl_cumulative = current_cumulative

            normalize_pl_item_signs(pl_data, groups)
            pl_monthly[month_name] = pl_data

        else:
            print(f"  * Fetching month: {month_name} (FY start: {fy_start.strftime('%d-%b-%Y')} to {m_end.strftime('%d-%b-%Y')}) [No transactions, using carry-forward]...")
            logger.info(f"No vouchers for {month_name} in Tally. Using carry-forward data.")
            
            tb_data = last_tb[:]
            bs_data = last_bs[:]
            
            tb_monthly[month_name] = tb_data
            bs_monthly[month_name] = bs_data
            pl_monthly[month_name] = []

    # Final deduplication check right before report dataset assembly
    tb_master = deduplicate_and_aggregate_items(tb_master, "Particulars", group_parent_map, ledger_parent, "Trial Balance Master Final")
    bs_master = deduplicate_and_aggregate_items(bs_master, "name", group_parent_map, ledger_parent, "Balance Sheet Master Final")
    pl_master = deduplicate_and_aggregate_items(pl_master, "name", group_parent_map, ledger_parent, "Profit & Loss Master Final")

    for month_name in tb_monthly:
        tb_monthly[month_name] = deduplicate_and_aggregate_items(tb_monthly[month_name], "Particulars", group_parent_map, ledger_parent, f"Trial Balance {month_name} Final")
    for month_name in bs_monthly:
        bs_monthly[month_name] = deduplicate_and_aggregate_items(bs_monthly[month_name], "name", group_parent_map, ledger_parent, f"Balance Sheet {month_name} Final")
    for month_name in pl_monthly:
        pl_monthly[month_name] = deduplicate_and_aggregate_items(pl_monthly[month_name], "name", group_parent_map, ledger_parent, f"Profit & Loss {month_name} Final")

    # 3e. Build financial statements report
    comp_processing_time = time.time() - comp_start_time
    config_obj = ReportConfig(
        company_name=company,
        months=months,
        output_dir=output_path,
        is_detailed=is_detailed,
        processing_time=comp_processing_time
    )
    dataset_obj = FinancialStatementDataset(
        tb_master=tb_master,
        tb_monthly=tb_monthly,
        pl_master=pl_master,
        pl_monthly=pl_monthly,
        bs_master=bs_master,
        bs_monthly=bs_monthly
    )
    fin_builder = FinancialReportBuilder(
        config=config_obj,
        dataset=dataset_obj,
        bank_ledgers=bank_ledgers,
        vouchers=vouchers,
        groups=groups,
        ledgers=ledgers
    )
    fin_filepath = fin_builder.build()
    
    count = getattr(fin_builder, 'total_imported_records', 0)
    return count


def execute_export(selected_companies: List[str], start_date: datetime.date, end_date: datetime.date, output_path: str, is_detailed: bool) -> bool:
    """Core export execution logic shared between CLI and GUI modes."""
    client = TallyClient()
    success_count = 0
    failure_count = 0
    total_records = 0
    start_time_all = time.time()
    
    for idx, company in enumerate(selected_companies, 1):
        print(f"{Colors.OKCYAN}[{idx}/{len(selected_companies)}] Processing: {Colors.BOLD}{company}{Colors.ENDC}...")
        logger.info(f"--- Processing Company: {company} ---")
        try:
            count = _process_single_company(idx, company, client, start_date, end_date, output_path, is_detailed, len(selected_companies))
            total_records += count
            success_count += 1
        except PermissionError as e:
            failure_count += 1
            print(f"  {Colors.FAIL}[FILE LOCKED] {e}{Colors.ENDC}")
            logger.error(f"Permission error for company {company}: {e}")
        except Exception as e:
            failure_count += 1
            print(f"  {Colors.FAIL}[ERROR] FAILED: {e}{Colors.ENDC}")
            logger.error(f"Error processing company {company}: {e}", exc_info=True)
            
    total_elapsed = time.time() - start_time_all
    print(f"\n{Colors.BOLD}{Colors.OKBLUE}==================================================")
    print("                    SUMMARY                       ")
    print(f"=================================================={Colors.ENDC}")
    print(f"Total Companies processed : {len(selected_companies)}")
    print(f"Success                   : {Colors.OKGREEN}{success_count}{Colors.ENDC}")
    print(f"Failures                  : {Colors.FAIL if failure_count > 0 else Colors.OKGREEN}{failure_count}{Colors.ENDC}")
    print(f"Total transactions saved  : {total_records}")
    print(f"Total time taken          : {total_elapsed:.2f} seconds")
    print(f"==================================================\n")
    
    logger.info(f"Export completed. Success: {success_count}, Failed: {failure_count}, Time: {total_elapsed:.2f}s")
    return success_count > 0


def run_export() -> bool:
    """CLI orchestrator invocation wrapper under 40 lines of code."""
    from backend.orchestrator import TallyConsoleOrchestrator
    orchestrator = TallyConsoleOrchestrator()
    return orchestrator.run_cli(execute_export)


if __name__ == "__main__":
    # Check if GUI or CLI mode should run
    is_cli = "--cli" in sys.argv
    
    if is_cli:
        try:
            while True:
                run_export()
                choice = input(f"\n{Colors.BOLD}{Colors.OKCYAN}Do you want to run another export? (y/n) [Default: n]: {Colors.ENDC}").strip().lower()
                if choice not in ('y', 'yes'):
                    print(f"\n{Colors.OKGREEN}Exiting. Thank you!{Colors.ENDC}")
                    break
        except KeyboardInterrupt:
            print(f"\n{Colors.WARNING}Process interrupted by user.{Colors.ENDC}")
        except Exception as e:
            print(f"\n{Colors.FAIL}Fatal application error: {e}{Colors.ENDC}")
        finally:
            input("Press Enter to exit...")
    else:
        # Phase 4 GUI implementation
        from ui.app import run_gui
        run_gui()
