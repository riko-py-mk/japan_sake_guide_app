# Japanese Sake Guide App | 日本酒ガイドアプリ

An AI-powered web application to help users discover and learn about Japanese sake (nihonshu). Built with Streamlit, LangGraph, and OpenAI.

日本酒（にほんしゅ）の発見と学習をサポートするAI搭載ウェブアプリケーション。Streamlit、LangGraph、OpenAIで構築。

## Features | 機能

- **Sake Recommendations** | おすすめ検索: Get personalized sake recommendations based on your preferences
- **Sake Information** | 銘柄情報: Learn about specific sake brands, breweries, and production methods
- **Rankings** | ランキング: Access top-rated sake from trusted sources (Sakenowa, Saketime)
- **Sake Network Graph** | 日本酒ネットワーク: Interactive network visualization connecting top-ranked sake to their home prefectures and flavor profiles
- **Social Media Search** | SNS検索: Find sake-related content on Twitter/X, Instagram, and Facebook
- **Location Search** | 場所検索: Find sake shops and restaurants with interactive maps, photos, and reviews powered by Google Maps
- **Online Shop Search** | オンライン購入: Search for sake on specialized online sake shops
- **Sake Photo Map** | 日本酒フォトマップ: Share bottle photos and see them on a map at the brewery that made them
- **Bilingual Support** | 日英対応: Full support for both Japanese and English

## Tech Stack | 技術スタック

- **Frontend**: [Streamlit](https://streamlit.io/)
- **Agent Framework**: [LangGraph](https://langchain-ai.github.io/langgraph/)
- **LLM**: [OpenAI GPT-6 Luna](https://openai.com/) (configurable via `OPENAI_MODEL`)
- **Web Search**: [Tavily API](https://tavily.com/)
- **Maps & Places**: [Google Maps API](https://developers.google.com/maps) & [Google Places API](https://developers.google.com/maps/documentation/places/web-service)
- **Deployment**: [Streamlit Cloud](https://streamlit.io/cloud)

## Data Sources | データソース

The app retrieves sake information from:
- [Sakenowa](https://sakenowa.com/en/ranking) - Japanese sake database with rankings
- [Saketime](https://www.saketime.jp/ranking/) - Japanese sake ranking site
- Social media platforms: Twitter/X, Instagram, Facebook (via Tavily web search)
- Google Maps & Places API - Location data with photos, reviews, and ratings
- Online sake shops: jizake.com, matsuzaki-shop.jp, sakenomy.jp, and more

## Quick Start | クイックスタート

### Prerequisites | 必要条件

- Python 3.10+
- OpenAI API key
- Tavily API key
- Google Maps API key (with Maps JavaScript API and Places API enabled)

### Local Development | ローカル開発

1. **Clone the repository | リポジトリをクローン**
   ```bash
   git clone https://github.com/yourusername/japan_sake_guide_app.git
   cd japan_sake_guide_app
   ```

2. **Create virtual environment | 仮想環境を作成**
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```

3. **Install dependencies | 依存関係をインストール**
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure secrets | シークレットを設定**
   ```bash
   cp secrets.toml.example .streamlit/secrets.toml
   ```
   Edit `.streamlit/secrets.toml` and add your API keys:
   ```toml
   OPENAI_API_KEY = "your-openai-api-key"
   TAVILY_API_KEY = "your-tavily-api-key"
   GOOGLE_MAPS_API_KEY = "your-google-maps-api-key"
   INSTAGRAM_ACCESS_TOKEN = "optional-instagram-token"
   ```

5. **Run the app | アプリを起動**
   ```bash
   streamlit run app.py
   ```

6. Open your browser at `http://localhost:8501`

## Deploy to Streamlit Cloud | Streamlit Cloudへのデプロイ

1. **Fork/Push to GitHub**
   - Push this repository to your GitHub account

2. **Connect to Streamlit Cloud**
   - Go to [Streamlit Cloud](https://streamlit.io/cloud)
   - Click "New app"
   - Select your repository and `app.py` as the main file

3. **Configure Secrets**
   - In Streamlit Cloud settings, go to "Secrets"
   - Add your API keys:
   ```toml
   OPENAI_API_KEY = "your-openai-api-key"
   TAVILY_API_KEY = "your-tavily-api-key"
   GOOGLE_MAPS_API_KEY = "your-google-maps-api-key"
   INSTAGRAM_ACCESS_TOKEN = "optional-instagram-token"
   ```

4. **Deploy**
   - Click "Deploy" and wait for the app to build

## Project Structure | プロジェクト構造

```
japan_sake_guide_app/
├── app.py                  # Main Streamlit application
├── requirements.txt        # Python dependencies
├── secrets.toml.example    # Example secrets configuration
├── README.md              # User-facing documentation
├── CLAUDE.md              # Developer guide for AI assistants
├── SYSTEM_DIAGRAM.md      # System architecture diagrams
├── .streamlit/
│   └── config.toml        # Streamlit theme configuration
├── agents/
│   ├── __init__.py
│   ├── photo_analysis.py  # Label reading, web summary, brewery location
│   ├── sake_agent.py      # LangGraph agent workflow
│   └── tools.py           # Agent tools (web search, social media, maps)
├── config/
│   ├── __init__.py
│   └── settings.py        # Application settings
└── utils/
    ├── __init__.py
    ├── helpers.py         # Helper functions and constants
    ├── photo_image.py     # Photo clean-up and date taken (EXIF)
    ├── photo_map.py       # Sake Photo Map tab
    ├── photo_search.py    # Keyword search over uploaded photos
    ├── photo_store.py     # Photo storage in a GitHub repository
    ├── sake_brands.py     # Known brands, to check names read from labels
    ├── sake_brands.json   # Sakenowa brand list (refreshed daily)
    ├── sake_network.py    # Sake network graph visualization (streamlit-agraph)
    └── sake_ranking_fallback.json  # Cached sake ranking data (refreshed daily)
```

## Usage Examples | 使用例

### English
- "What are the top-rated sake this year?"
- "Tell me about Dassai 23"
- "Recommend a fruity sake for beginners"
- "What sake pairs well with sushi?"
- "Find Instagram posts about Kubota sake"
- "Search for #sake hashtag on social media"
- "Where can I drink sake in Tokyo?" (shows map)
- "Find sake shops in Kyoto" (shows interactive map)
- "Where can I buy Dassai online?"
- "I want to order Kubota Manju"
- Switch to the **Sake Network Graph** tab to explore sake by prefecture and flavor profile

### 日本語
- "今年人気の日本酒は何ですか？"
- "獺祭23について教えてください"
- "初心者におすすめのフルーティな日本酒は？"
- "寿司に合う日本酒を教えてください"
- "久保田のInstagram投稿を探して"
- "#日本酒 のSNS投稿を検索して"
- "東京で日本酒が飲める場所は？" (地図表示)
- "京都の日本酒販売店を探して" (インタラクティブ地図)
- "獺祭をネットで購入したい"
- "久保田 萬寿の通販を探して"
- **日本酒ネットワーク**タブで産地・フレーバー別にインタラクティブ探索

## API Keys | APIキー

### OpenAI API
1. Go to [OpenAI Platform](https://platform.openai.com/api-keys)
2. Create an account or sign in
3. Generate a new API key

### Tavily API
1. Go to [Tavily](https://tavily.com/)
2. Sign up for an account
3. Get your API key from the dashboard

### Google Maps API
1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project or select an existing one
3. Enable the following APIs:
   - **Maps JavaScript API**
   - **Places API**
   - **Geocoding API**
4. Go to "Credentials" and create an API key
5. (Recommended) Use two restricted keys. The app calls Google both from the server and
   from the visitor's browser, and the browser key is visible in the page source:
   - `GOOGLE_MAPS_API_KEY` (server): restrict to **Places API** and **Geocoding API**.
     Do **not** add an "HTTP referrers" restriction, or place search will be refused.
     Add an "IP addresses" restriction only if your host has fixed outbound IPs.
   - `GOOGLE_MAPS_BROWSER_KEY` (browser, optional): set an "HTTP referrers" restriction to
     your app's URL and allow **Maps JavaScript API** and **Places API** (for photos).
     If shop photos do not load, check whether the referrer restriction is the cause.

   If you set only `GOOGLE_MAPS_API_KEY`, it is used for both, so it must allow all three
   APIs and cannot have a referrer restriction.
6. Copy your API key(s)

**Important Notes:**
- Google Maps API requires a billing account, but provides $200 free credit per month
- The free tier is sufficient for most personal use cases
- Monitor your usage in the Google Cloud Console to avoid unexpected charges

### Sake Photo Map (Optional) | 日本酒フォトマップ

Visitors upload a bottle photo. The app reads the label, checks the name against Sakenowa's
list of about 3,300 brands (with a second look at the photo), looks the sake up on the web and,
after the visitor has checked the details, shows the photo on the map at the brewery's
address. Photos are stored in a GitHub repository, because Streamlit Cloud erases local
files on restart.

1. On GitHub, create a **separate repository** for the photos, for example `sake-photos`,
   and tick **Add a README file** (an empty repository does not work). Private is fine.
2. Create a [fine-grained personal access token](https://github.com/settings/personal-access-tokens):
   - Repository access: **Only select repositories**, and choose only the photo repository
   - Permissions: **Contents: Read and write**
   - Note the expiry date: uploads and the photo map stop working when the token expires
3. Add to your Streamlit secrets:
   ```toml
   PHOTO_GITHUB_TOKEN = "github_pat_..."
   PHOTO_GITHUB_REPO = "your-name/sake-photos"
   PHOTO_ADMIN_PASSWORD = "a-long-random-password"  # lets you delete photos
   ```
   `GOOGLE_MAPS_API_KEY` is required too, with the APIs listed above.

Good to know:
- The search field above the map finds photos by sake, brewery, address, description, date
  and season, in Japanese or English. Grade and the name in Roman letters are searchable for
  photos published since this feature was added.
- Photos go to a branch called `sake-photos` (change it with `PHOTO_GITHUB_BRANCH`). Never
  use the branch the app is deployed from: every upload would restart the app.
- Published photos are visible to everyone at once. GPS and other hidden data is removed.
- Deleting a photo removes it from the app, but **it stays in the repository's git history**.
  For a complete removal, delete the `sake-photos` branch or the repository.
- To limit cost, each visitor session can run 20 photo analyses or repeated searches, and
  the whole app 100 per day (`MAX_ANALYSES_...` in `utils/photo_map.py`).
- To measure label reading on your own photos, see `scripts/evaluate_photo_labels.py`.

### Instagram API (Optional)
For enhanced Instagram search:
1. Create a [Facebook Developer](https://developers.facebook.com/) account
2. Set up Instagram Basic Display API
3. Generate an access token

## Contributing | 貢献

Contributions are welcome! Please feel free to submit a Pull Request.

## License | ライセンス

MIT License

## Acknowledgments | 謝辞

- Sake data from [Sakenowa](https://sakenowa.com/) and [Saketime](https://www.saketime.jp/)
- Built with [Streamlit](https://streamlit.io/), [LangGraph](https://langchain-ai.github.io/langgraph/), and [OpenAI](https://openai.com/)
