"""行业归类：每家公司用哪一套估值方法、是不是周期股、跟哪些同行比、用哪个行业风险系数。

分类依据是成分股表里的 GICS 细分行业；GICS 的上级行业按标准的四级结构整理。
"""
from __future__ import annotations

# 估值方法
GENERAL, BANK, INSURANCE, REIT, BROKER, UTILITY, CAPTIVE = (
    "通用", "银行", "保险", "REITs", "券商资管", "公用事业", "带金融子公司")

BANK_SUBS = {"Diversified Banks", "Regional Banks", "Consumer Finance", "Commercial & Residential Mortgage Finance"}
INSURANCE_SUBS = {"Life & Health Insurance", "Multi-line Insurance", "Property & Casualty Insurance", "Reinsurance",
                  "Multi-Sector Holdings"}
BROKER_SUBS = {"Asset Management & Custody Banks", "Investment Banking & Brokerage"}
# 单独报告金融业务的公司（按它们的 10-K 认定）：金融子公司的借款是放贷生意的原料，不能算进企业价值
CAPTIVE_FINANCE = {"F", "GM", "CAT", "DE", "PCAR", "TXT"}

# AI 相关周期行业（放宽算法只对这几个行业）
AI_CYCLICAL_SUBS = {"Semiconductors", "Semiconductor Materials & Equipment", "Communications Equipment",
                    "Electronic Components", "Technology Hardware, Storage & Peripherals"}
NOT_AI = {"FSLR"}                       # 第一太阳能归在半导体里，其实是太阳能公司：不算 AI，按普通周期股处理
MEMORY = {"MU", "SNDK", "WDC", "STX"}   # 存储芯片和硬盘：跟着价格周期走，不用 AI 成长标准
# 观察表里"AI 相关"单独一段：上面五个行业，加云和大模型平台、AI 软件、数据中心的机房和设备（人工名单，只影响分段，不影响估值）
AI_RELATED_EXTRA = {"MSFT", "GOOGL", "AMZN", "META", "ORCL", "PLTR", "VRT", "GEV", "ETN", "EQIX", "DLR", "JBL", "FLEX"}
CYCLICAL_SECTORS = {"Energy", "Materials"}
CYCLICAL_SUBS = AI_CYCLICAL_SUBS | {
    "Automobile Manufacturers", "Automotive Parts & Equipment", "Passenger Airlines", "Homebuilding",
    "Construction Machinery & Heavy Transportation Equipment", "Agricultural & Farm Machinery", "Marine Transportation"}

# GICS 细分行业 → (行业, 行业组)
GICS_PARENT: dict[str, tuple[str, str]] = {}


def _g(group: str, industry: str, *subs: str) -> None:
    for s in subs:
        GICS_PARENT[s] = (industry, group)


_g("Media & Entertainment", "Media", "Advertising", "Broadcasting", "Cable & Satellite", "Publishing")
_g("Media & Entertainment", "Entertainment", "Interactive Home Entertainment", "Movies & Entertainment")
_g("Media & Entertainment", "Interactive Media & Services", "Interactive Media & Services")
_g("Telecommunication Services", "Diversified Telecommunication Services", "Integrated Telecommunication Services",
   "Alternative Carriers")
_g("Telecommunication Services", "Wireless Telecommunication Services", "Wireless Telecommunication Services")
_g("Consumer Discretionary Distribution & Retail", "Specialty Retail", "Apparel Retail", "Automotive Retail",
   "Computer & Electronics Retail", "Home Improvement Retail", "Homefurnishing Retail", "Other Specialty Retail")
_g("Consumer Discretionary Distribution & Retail", "Broadline Retail", "Broadline Retail")
_g("Consumer Discretionary Distribution & Retail", "Distributors", "Distributors")
_g("Consumer Durables & Apparel", "Textiles, Apparel & Luxury Goods", "Apparel, Accessories & Luxury Goods", "Footwear")
_g("Consumer Durables & Apparel", "Household Durables", "Consumer Electronics", "Homebuilding", "Household Appliances")
_g("Consumer Durables & Apparel", "Leisure Products", "Leisure Products")
_g("Automobiles & Components", "Automobiles", "Automobile Manufacturers")
_g("Automobiles & Components", "Automobile Components", "Automotive Parts & Equipment")
_g("Consumer Services", "Hotels, Restaurants & Leisure", "Casinos & Gaming", "Hotels, Resorts & Cruise Lines", "Restaurants")
_g("Consumer Services", "Diversified Consumer Services", "Specialized Consumer Services")
_g("Food, Beverage & Tobacco", "Food Products", "Agricultural Products & Services", "Packaged Foods & Meats")
_g("Food, Beverage & Tobacco", "Beverages", "Distillers & Vintners", "Soft Drinks & Non-alcoholic Beverages", "Brewers")
_g("Food, Beverage & Tobacco", "Tobacco", "Tobacco")
_g("Consumer Staples Distribution & Retail", "Consumer Staples Distribution & Retail",
   "Consumer Staples Merchandise Retail", "Food Distributors", "Food Retail")
_g("Household & Personal Products", "Household Products", "Household Products")
_g("Household & Personal Products", "Personal Care Products", "Personal Care Products")
_g("Energy", "Oil, Gas & Consumable Fuels", "Integrated Oil & Gas", "Oil & Gas Exploration & Production",
   "Oil & Gas Refining & Marketing", "Oil & Gas Storage & Transportation")
_g("Energy", "Energy Equipment & Services", "Oil & Gas Equipment & Services")
_g("Financial Services", "Capital Markets", "Asset Management & Custody Banks", "Financial Exchanges & Data",
   "Investment Banking & Brokerage")
_g("Financial Services", "Financial Services", "Commercial & Residential Mortgage Finance", "Multi-Sector Holdings",
   "Transaction & Payment Processing Services")
_g("Financial Services", "Consumer Finance", "Consumer Finance")
_g("Banks", "Banks", "Diversified Banks", "Regional Banks")
_g("Insurance", "Insurance", "Insurance Brokers", "Life & Health Insurance", "Multi-line Insurance",
   "Property & Casualty Insurance", "Reinsurance")
_g("Pharmaceuticals, Biotechnology & Life Sciences", "Biotechnology", "Biotechnology")
_g("Pharmaceuticals, Biotechnology & Life Sciences", "Pharmaceuticals", "Pharmaceuticals")
_g("Pharmaceuticals, Biotechnology & Life Sciences", "Life Sciences Tools & Services", "Life Sciences Tools & Services")
_g("Health Care Equipment & Services", "Health Care Equipment & Supplies", "Health Care Equipment", "Health Care Supplies")
_g("Health Care Equipment & Services", "Health Care Providers & Services", "Health Care Distributors",
   "Health Care Facilities", "Health Care Services", "Managed Health Care")
_g("Health Care Equipment & Services", "Health Care Technology", "Health Care Technology")
_g("Capital Goods", "Aerospace & Defense", "Aerospace & Defense")
_g("Capital Goods", "Machinery", "Agricultural & Farm Machinery",
   "Construction Machinery & Heavy Transportation Equipment", "Industrial Machinery & Supplies & Components")
_g("Capital Goods", "Building Products", "Building Products")
_g("Capital Goods", "Construction & Engineering", "Construction & Engineering")
_g("Capital Goods", "Electrical Equipment", "Electrical Components & Equipment", "Heavy Electrical Equipment")
_g("Capital Goods", "Industrial Conglomerates", "Industrial Conglomerates")
_g("Capital Goods", "Trading Companies & Distributors", "Trading Companies & Distributors")
_g("Transportation", "Air Freight & Logistics", "Air Freight & Logistics")
_g("Transportation", "Ground Transportation", "Cargo Ground Transportation", "Passenger Ground Transportation",
   "Rail Transportation")
_g("Transportation", "Passenger Airlines", "Passenger Airlines")
_g("Commercial & Professional Services", "Professional Services", "Data Processing & Outsourced Services",
   "Human Resource & Employment Services", "Research & Consulting Services")
_g("Commercial & Professional Services", "Commercial Services & Supplies", "Diversified Support Services",
   "Environmental & Facilities Services")
_g("Software & Services", "Software", "Application Software", "Systems Software")
_g("Software & Services", "IT Services", "IT Consulting & Other Services", "Internet Services & Infrastructure")
_g("Technology Hardware & Equipment", "Communications Equipment", "Communications Equipment")
_g("Technology Hardware & Equipment", "Electronic Equipment, Instruments & Components", "Electronic Components",
   "Electronic Equipment & Instruments", "Electronic Manufacturing Services", "Technology Distributors")
_g("Technology Hardware & Equipment", "Technology Hardware, Storage & Peripherals",
   "Technology Hardware, Storage & Peripherals")
_g("Semiconductors & Semiconductor Equipment", "Semiconductors & Semiconductor Equipment", "Semiconductors",
   "Semiconductor Materials & Equipment")
_g("Materials", "Chemicals", "Commodity Chemicals", "Fertilizers & Agricultural Chemicals", "Industrial Gases",
   "Specialty Chemicals", "Diversified Chemicals")
_g("Materials", "Construction Materials", "Construction Materials")
_g("Materials", "Metals & Mining", "Copper", "Gold", "Steel", "Aluminum")
_g("Materials", "Containers & Packaging", "Metal, Glass & Plastic Containers",
   "Paper & Plastic Packaging Products & Materials")
_g("Real Estate", "Real Estate Management & Development", "Real Estate Services")
_g("Utilities", "Electric & Multi", "Electric Utilities", "Multi-Utilities")
_g("Utilities", "Gas Utilities", "Gas Utilities")
_g("Utilities", "Independent Power and Renewable Electricity Producers", "Independent Power Producers & Energy Traders")
_g("Utilities", "Water Utilities", "Water Utilities")

# GICS 细分行业 → Damodaran 的行业分类（取行业风险系数用）。没列到的用"Total Market (without financials)"并标出来。
DAMODARAN = {
    "Advertising": "Advertising", "Broadcasting": "Broadcasting", "Cable & Satellite": "Cable TV",
    "Integrated Telecommunication Services": "Telecom. Services", "Interactive Home Entertainment": "Software (Entertainment)",
    "Interactive Media & Services": "Software (Internet)", "Movies & Entertainment": "Entertainment",
    "Publishing": "Publishing & Newspapers", "Wireless Telecommunication Services": "Telecom (Wireless)",
    "Apparel Retail": "Retail (Special Lines)", "Apparel, Accessories & Luxury Goods": "Apparel",
    "Automobile Manufacturers": "Auto & Truck", "Automotive Parts & Equipment": "Auto Parts",
    "Automotive Retail": "Retail (Automotive)", "Broadline Retail": "Retail (General)", "Casinos & Gaming": "Hotel/Gaming",
    "Computer & Electronics Retail": "Retail (Special Lines)", "Consumer Electronics": "Electronics (Consumer & Office)",
    "Distributors": "Retail (Distributors)", "Footwear": "Shoe", "Home Improvement Retail": "Retail (Building Supply)",
    "Homebuilding": "Homebuilding", "Homefurnishing Retail": "Retail (Special Lines)",
    "Hotels, Resorts & Cruise Lines": "Hotel/Gaming", "Household Appliances": "Furn/Home Furnishings",
    "Leisure Products": "Recreation", "Other Specialty Retail": "Retail (Special Lines)", "Restaurants": "Restaurant/Dining",
    "Specialized Consumer Services": "Business & Consumer Services", "Agricultural Products & Services": "Farming/Agriculture",
    "Consumer Staples Merchandise Retail": "Retail (General)", "Distillers & Vintners": "Beverage (Alcoholic)",
    "Food Distributors": "Food Wholesalers", "Food Retail": "Retail (Grocery and Food)", "Household Products": "Household Products",
    "Packaged Foods & Meats": "Food Processing", "Personal Care Products": "Household Products",
    "Soft Drinks & Non-alcoholic Beverages": "Beverage (Soft)", "Tobacco": "Tobacco",
    "Integrated Oil & Gas": "Oil/Gas (Integrated)", "Oil & Gas Equipment & Services": "Oilfield Svcs/Equip.",
    "Oil & Gas Exploration & Production": "Oil/Gas (Production and Exploration)",
    "Oil & Gas Refining & Marketing": "Oil/Gas (Integrated)", "Oil & Gas Storage & Transportation": "Oil/Gas Distribution",
    "Asset Management & Custody Banks": "Investments & Asset Management",
    "Commercial & Residential Mortgage Finance": "Financial Svcs. (Non-bank & Insurance)",
    "Consumer Finance": "Financial Svcs. (Non-bank & Insurance)", "Diversified Banks": "Bank (Money Center)",
    "Financial Exchanges & Data": "Information Services", "Insurance Brokers": "Insurance (General)",
    "Investment Banking & Brokerage": "Brokerage & Investment Banking", "Life & Health Insurance": "Insurance (Life)",
    "Multi-Sector Holdings": "Insurance (General)", "Multi-line Insurance": "Insurance (General)",
    "Property & Casualty Insurance": "Insurance (Prop/Cas.)", "Regional Banks": "Banks (Regional)",
    "Reinsurance": "Reinsurance", "Transaction & Payment Processing Services": "Information Services",
    "Biotechnology": "Drugs (Biotechnology)", "Health Care Distributors": "Healthcare Support Services",
    "Health Care Equipment": "Healthcare Products", "Health Care Facilities": "Hospitals/Healthcare Facilities",
    "Health Care Services": "Healthcare Support Services", "Health Care Supplies": "Healthcare Products",
    "Health Care Technology": "Heathcare Information and Technology", "Life Sciences Tools & Services": "Healthcare Products",
    "Managed Health Care": "Healthcare Support Services", "Pharmaceuticals": "Drugs (Pharmaceutical)",
    "Aerospace & Defense": "Aerospace/Defense", "Agricultural & Farm Machinery": "Machinery",
    "Air Freight & Logistics": "Transportation", "Building Products": "Building Materials",
    "Cargo Ground Transportation": "Trucking", "Construction & Engineering": "Engineering/Construction",
    "Construction Machinery & Heavy Transportation Equipment": "Machinery",
    "Data Processing & Outsourced Services": "Information Services", "Diversified Support Services": "Business & Consumer Services",
    "Electrical Components & Equipment": "Electrical Equipment", "Environmental & Facilities Services": "Environmental & Waste Services",
    "Heavy Electrical Equipment": "Electrical Equipment", "Human Resource & Employment Services": "Business & Consumer Services",
    "Industrial Conglomerates": "Diversified", "Industrial Machinery & Supplies & Components": "Machinery",
    "Passenger Airlines": "Air Transport", "Passenger Ground Transportation": "Transportation",
    "Rail Transportation": "Transportation (Railroads)", "Research & Consulting Services": "Information Services",
    "Trading Companies & Distributors": "Retail (Distributors)", "Application Software": "Software (System & Application)",
    "Communications Equipment": "Telecom. Equipment", "Electronic Components": "Electronics (General)",
    "Electronic Equipment & Instruments": "Electronics (General)", "Electronic Manufacturing Services": "Electronics (General)",
    "IT Consulting & Other Services": "Computer Services", "Internet Services & Infrastructure": "Software (Internet)",
    "Semiconductor Materials & Equipment": "Semiconductor Equip", "Semiconductors": "Semiconductor",
    "Systems Software": "Software (System & Application)", "Technology Distributors": "Retail (Distributors)",
    "Technology Hardware, Storage & Peripherals": "Computers/Peripherals", "Commodity Chemicals": "Chemical (Basic)",
    "Construction Materials": "Construction Supplies", "Copper": "Metals & Mining",
    "Fertilizers & Agricultural Chemicals": "Chemical (Basic)", "Gold": "Precious Metals", "Industrial Gases": "Chemical (Specialty)",
    "Metal, Glass & Plastic Containers": "Packaging & Container",
    "Paper & Plastic Packaging Products & Materials": "Packaging & Container", "Specialty Chemicals": "Chemical (Specialty)",
    "Steel": "Steel", "Real Estate Services": "Real Estate (Operations & Services)", "Electric Utilities": "Utility (General)",
    "Gas Utilities": "Utility (General)", "Independent Power Producers & Energy Traders": "Power",
    "Multi-Utilities": "Utility (General)", "Water Utilities": "Utility (Water)",
}


def method_of(ticker: str, sector: str, sub: str) -> str:
    if ticker in CAPTIVE_FINANCE:
        return CAPTIVE
    if sub in BANK_SUBS:
        return BANK
    if sub in INSURANCE_SUBS:
        return INSURANCE
    if sub in BROKER_SUBS:
        return BROKER
    if "REIT" in (sub or ""):
        return REIT
    if sector == "Utilities":
        return UTILITY
    return GENERAL


def listed_cyclical(sector: str, sub: str) -> bool:
    return sector in CYCLICAL_SECTORS or sub in CYCLICAL_SUBS


def ai_related(ticker: str, sub: str) -> bool:
    return ai_cyclical(ticker, sub) or ticker in AI_RELATED_EXTRA


def ai_cyclical(ticker: str, sub: str) -> bool:
    return sub in AI_CYCLICAL_SUBS and ticker not in NOT_AI


def damodaran_name(sub: str) -> str:
    if "REIT" in (sub or ""):
        return "R.E.I.T."
    return DAMODARAN.get(sub, "Total Market (without financials)")


def parents(sub: str, sector: str) -> tuple[str, str]:
    """(行业, 行业组)。REITs 各细分都归到"Equity REITs"。表里没有的细分行业退到板块。"""
    if "REIT" in (sub or ""):
        return "Equity REITs", "Equity REITs"
    return GICS_PARENT.get(sub, (f"{sector}（未归类）", sector))
