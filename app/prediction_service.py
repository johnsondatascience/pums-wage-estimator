"""
Wage Prediction Service

Handles model loading, training, and predictions for the wage estimation web service.
Supports training models on data subsets based on sample size and survey weights.

Enhanced with:
- Quantile regression for full conditional distribution
- Conformal prediction for valid confidence intervals
- Industry×Occupation interactions
- Field of degree features
"""

import numpy as np
import pandas as pd
import joblib
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, field
import logging

from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler, OneHotEncoder
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import (
    GradientBoostingRegressor, 
    RandomForestRegressor,
    HistGradientBoostingRegressor
)
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score
from joblib import Parallel, delayed
import os

# LightGBM for memory-efficient training on large datasets
try:
    import lightgbm as lgb
    LIGHTGBM_AVAILABLE = True
except ImportError:
    LIGHTGBM_AVAILABLE = False
    logging.warning("LightGBM not installed. Run: pip install lightgbm")

# Set number of parallel jobs - limit to avoid memory explosion
# For quantile models, we train SEQUENTIALLY to save memory
N_JOBS = os.cpu_count() or 4
N_JOBS_MEMORY_SAFE = min(4, N_JOBS)  # Limit parallelism for memory safety

# Conformal prediction for valid confidence intervals
# Note: MAPIE 1.3.0+ changed API - MapieRegressor replaced with CrossConformalRegressor
try:
    from mapie.regression import CrossConformalRegressor
    MAPIE_AVAILABLE = True
    MAPIE_CLASS = CrossConformalRegressor
except ImportError:
    try:
        # Fallback for older MAPIE versions
        from mapie.regression import MapieRegressor
        MAPIE_AVAILABLE = True
        MAPIE_CLASS = MapieRegressor
    except ImportError:
        MAPIE_AVAILABLE = False
        MAPIE_CLASS = None
        logging.warning("MAPIE not installed. Conformal prediction unavailable. Run: pip install mapie")

import sys
sys.path.insert(0, str(Path(__file__).parent.parent / 'src'))

from codebook import (
    STATE_CODES,
    EDUCATION_CATEGORIES,
    SEX_VALUES,
    COW_VALUES,
    FIELD_OF_DEGREE_VALUES,
    get_education_category,
)

logger = logging.getLogger(__name__)

# Quantile levels for distribution prediction
QUANTILE_LEVELS = [0.10, 0.25, 0.50, 0.75, 0.90]

# Education years mapping
EDUCATION_YEARS = {
    1: 0, 2: 0, 3: 0,
    4: 1, 5: 2, 6: 3, 7: 4,
    8: 5, 9: 6, 10: 7, 11: 8,
    12: 9, 13: 10, 14: 11, 15: 11,
    16: 12, 17: 12,
    18: 13, 19: 14,
    20: 14,
    21: 16,
    22: 18,
    23: 20,
    24: 21
}

# Reverse mapping for education category to years
EDUCATION_CATEGORY_YEARS = {
    'Less than high school': 10,
    'High school diploma': 12,
    'Some college': 14,
    "Associate's degree": 14,
    "Bachelor's degree": 16,
    "Master's degree": 18,
    'Professional degree': 20,
    'Doctorate degree': 21
}


@dataclass
class PredictionInput:
    """Input data for wage prediction."""
    state: str  # State code (e.g., '06' for California)
    age: int
    sex: int  # 1=Male, 2=Female
    education_level: str  # Education category string
    field_of_degree: Optional[str] = None  # Field of degree code
    occupation_code: Optional[str] = None  # 2-digit occupation major group
    industry_code: Optional[str] = None  # 2-digit industry major group
    years_experience: Optional[int] = None  # If not provided, estimated from age/education
    hours_per_week: int = 40
    class_of_worker: int = 1  # Default: private for-profit
    # User-adjustable factors for addressing model limitations
    tenure_years: Optional[int] = None  # Years at current employer
    negotiation_skill: int = 0  # -10 (below avg) to +10 (excellent)
    performance_percentile: int = 50  # Self-assessed performance (10-90)


@dataclass
class QuantilePrediction:
    """Quantile prediction results for full conditional distribution."""
    quantile: float
    wage: float
    
    
@dataclass
class PredictionResult:
    """Result of wage prediction with enhanced uncertainty quantification."""
    predicted_wage: float
    confidence_interval_low: float
    confidence_interval_high: float
    model_r2: float
    sample_size: int
    features_used: List[str]
    # Enhanced predictions
    quantile_predictions: Optional[List[QuantilePrediction]] = None  # Full distribution
    conformal_interval_low: Optional[float] = None  # Valid coverage guarantee
    conformal_interval_high: Optional[float] = None
    adjusted_wage: Optional[float] = None  # After user adjustments
    adjustment_factors: Optional[Dict[str, float]] = None  # Breakdown of adjustments


@dataclass
class ModelMetadata:
    """Metadata about a trained model."""
    model_type: str
    r2_score: float
    rmse: float
    mae: float
    sample_size: int
    training_date: str
    feature_names: List[str]
    subset_criteria: Optional[Dict[str, Any]] = None
    # Enhanced model info
    has_quantile_models: bool = False
    has_conformal: bool = False
    quantile_levels: List[float] = field(default_factory=lambda: QUANTILE_LEVELS)


class WagePredictionService:
    """Service for wage prediction using PUMS data.
    
    Enhanced with:
    - Quantile regression for full conditional wage distribution
    - Conformal prediction for valid confidence intervals
    - Industry×Occupation interaction features
    - Field of degree features
    - User-adjustable factors (negotiation, tenure, performance)
    """
    
    def __init__(self, models_dir: Optional[Path] = None, data_dir: Optional[Path] = None):
        self.models_dir = models_dir or Path(__file__).parent.parent / 'models'
        self.data_dir = data_dir or Path(__file__).parent.parent / 'data'
        self.models_dir.mkdir(exist_ok=True)
        
        self.model = None
        self.preprocessor = None
        self.metadata: Optional[ModelMetadata] = None
        
        # Quantile regression models (dict: quantile -> model)
        self.quantile_models: Dict[float, Any] = {}
        
        # Conformal prediction wrapper
        self.conformal_model = None
        
        # Feature configuration - enhanced with interaction and degree field
        self.numeric_features = [
            'agep', 'experience', 'experience_sq', 'wkhp', 'education_years'
        ]
        self.categorical_features = [
            'sex', 'education_category', 'st', 'cow', 'occp_major', 'indp_major',
            'occ_ind_interaction',  # NEW: Captures employer/industry effects
            'fod_category'  # NEW: Field of degree (for specialized skills proxy)
        ]
        
    def find_latest_data_file(self) -> Optional[Path]:
        """Find the most recent PUMS person data file.
        
        Returns:
            Path to the latest data file, or None if no files found.
        """
        person_files = list(self.data_dir.glob('pums_person_*.csv'))
        if not person_files:
            return None
        
        # Extract years and find the latest
        files_with_years = []
        for f in person_files:
            try:
                year = int(f.stem.split('_')[-1])
                files_with_years.append((year, f))
            except ValueError:
                continue
        
        if not files_with_years:
            return None
        
        # Sort by year descending and return the latest
        files_with_years.sort(key=lambda x: x[0], reverse=True)
        return files_with_years[0][1]
    
    def load_data(self, subset_criteria: Optional[Dict[str, Any]] = None) -> pd.DataFrame:
        """
        Load PUMS person data with optional filtering.
        
        Automatically finds and uses the latest available data file.
        
        Args:
            subset_criteria: Optional dict with filtering criteria like:
                - states: List of state codes to include
                - min_age, max_age: Age range
                - education_levels: List of education categories
                - min_sample_weight: Minimum survey weight threshold
                - year: Specific year to load (overrides auto-detection)
        """
        # Check if a specific year is requested
        if subset_criteria and 'year' in subset_criteria:
            data_path = self.data_dir / f"pums_person_{subset_criteria['year']}.csv"
        else:
            # Auto-detect latest data file
            data_path = self.find_latest_data_file()
            if data_path is None:
                # Fall back to legacy paths
                for year in [2024, 2023, 2022]:
                    legacy_path = self.data_dir / f'pums_person_{year}.csv'
                    if legacy_path.exists():
                        data_path = legacy_path
                        break
        
        if data_path is None or not data_path.exists():
            raise FileNotFoundError(
                f"No PUMS data file found in {self.data_dir}. "
                f"Run: python main.py --collect-latest person"
            )
        
        df = pd.read_csv(data_path, low_memory=False)
        logger.info(f"Loaded {len(df):,} records from {data_path}")
        
        # Base filtering: working population with positive wages
        df = df[
            (df['wagp'] > 0) &
            (df['agep'] >= 18) & (df['agep'] <= 70) &
            (df['esr'].isin([1, 2, 4, 5]))
        ].copy()
        
        # Apply subset criteria
        if subset_criteria:
            if 'states' in subset_criteria:
                df = df[df['st'].astype(str).str.zfill(2).isin(subset_criteria['states'])]
            if 'min_age' in subset_criteria:
                df = df[df['agep'] >= subset_criteria['min_age']]
            if 'max_age' in subset_criteria:
                df = df[df['agep'] <= subset_criteria['max_age']]
            if 'min_sample_weight' in subset_criteria:
                df = df[df['pwgtp'] >= subset_criteria['min_sample_weight']]
        
        logger.info(f"After filtering: {len(df):,} records")
        return df
    
    def prepare_features(self, df: pd.DataFrame) -> pd.DataFrame:
        """Prepare features for modeling.
        
        Enhanced with:
        - Industry×Occupation interaction (captures employer/company effects)
        - Field of degree categorization (captures specialized skills)
        """
        df = df.copy()
        
        # Create derived features
        df['education_years'] = df['schl'].map(EDUCATION_YEARS)
        df['education_category'] = df['schl'].apply(get_education_category)
        df['experience'] = (df['agep'] - df['education_years'] - 6).clip(lower=0)
        df['experience_sq'] = df['experience'] ** 2
        df['log_wagp'] = np.log1p(df['wagp'])
        
        # Occupation and industry major groups
        df['occp_major'] = df['occp'].astype(str).str[:2]
        df['indp_major'] = df['indp'].astype(str).str[:2]
        
        # NEW: Industry×Occupation interaction feature
        # Captures that "Management in Finance" pays differently than "Management in Education"
        df['occ_ind_interaction'] = df['occp_major'] + '_' + df['indp_major']
        
        # NEW: Field of degree categorization (for specialized skills proxy)
        # Group into broader categories to avoid sparse features
        df['fod_category'] = self._categorize_field_of_degree(df)
        
        # Ensure string types for categorical
        for col in self.categorical_features:
            if col in df.columns:
                df[col] = df[col].astype(str)
        
        return df
    
    def _categorize_field_of_degree(self, df: pd.DataFrame) -> pd.Series:
        """Categorize field of degree into broader groups.
        
        PUMS FOD1P codes are 4-digit. We map to broader categories:
        - STEM (Science, Technology, Engineering, Math)
        - Business
        - Healthcare
        - Education
        - Arts & Humanities
        - Social Sciences
        - Other/Unknown
        """
        if 'fod1p' not in df.columns:
            return pd.Series(['Unknown'] * len(df), index=df.index)
        
        def categorize(code):
            if pd.isna(code) or code == '' or str(code) == 'nan':
                return 'Unknown'
            try:
                code = int(float(code))
            except (ValueError, TypeError):
                return 'Unknown'
            
            # STEM fields (engineering, CS, math, physical sciences)
            if 1100 <= code <= 1199:  # Agriculture
                return 'Other'
            elif 1300 <= code <= 1399:  # Environment/Natural Resources
                return 'STEM'
            elif 1400 <= code <= 1499:  # Architecture
                return 'STEM'
            elif 1500 <= code <= 1599:  # Area/Ethnic Studies
                return 'Social Sciences'
            elif 1900 <= code <= 1999:  # Communications
                return 'Arts & Humanities'
            elif 2000 <= code <= 2199:  # Computer Science & IT
                return 'STEM'
            elif 2300 <= code <= 2399:  # Education
                return 'Education'
            elif 2400 <= code <= 2599:  # Engineering
                return 'STEM'
            elif 2600 <= code <= 2699:  # Languages & Literature
                return 'Arts & Humanities'
            elif 3200 <= code <= 3299:  # Liberal Arts
                return 'Arts & Humanities'
            elif 3300 <= code <= 3399:  # Library Science
                return 'Other'
            elif 3400 <= code <= 3499:  # Biology
                return 'STEM'
            elif 3500 <= code <= 3599:  # Math & Statistics
                return 'STEM'
            elif 3600 <= code <= 3699:  # Military Tech
                return 'Other'
            elif 3700 <= code <= 3799:  # Multidisciplinary
                return 'Other'
            elif 4000 <= code <= 4099:  # Physical Sciences
                return 'STEM'
            elif 4100 <= code <= 4199:  # Nuclear/Industrial/other science
                return 'STEM'
            elif 4800 <= code <= 4899:  # Philosophy & Religion
                return 'Arts & Humanities'
            elif 5000 <= code <= 5099:  # Psychology
                return 'Social Sciences'
            elif 5100 <= code <= 5199:  # Criminal Justice
                return 'Social Sciences'
            elif 5200 <= code <= 5299:  # Public Admin
                return 'Social Sciences'
            elif 5300 <= code <= 5399:  # Social Sciences
                return 'Social Sciences'
            elif 5400 <= code <= 5499:  # Construction
                return 'Other'
            elif 5500 <= code <= 5599:  # Precision Production
                return 'Other'
            elif 5600 <= code <= 5699:  # Transportation
                return 'Other'
            elif 5700 <= code <= 5799:  # Visual & Performing Arts
                return 'Arts & Humanities'
            elif 6000 <= code <= 6199:  # Health Professions
                return 'Healthcare'
            elif 6200 <= code <= 6299:  # Business
                return 'Business'
            elif 6400 <= code <= 6499:  # History
                return 'Arts & Humanities'
            else:
                return 'Unknown'
        
        return df['fod1p'].apply(categorize)
    
    def train_model(
        self,
        subset_criteria: Optional[Dict[str, Any]] = None,
        model_type: str = 'lightgbm',
        min_records: int = 1000,
        use_sample_weights: bool = True,
        train_quantiles: bool = True,
        train_conformal: bool = True,
        verbose: bool = True
    ) -> ModelMetadata:
        """
        Train a wage prediction model with optional quantile and conformal models.
        
        Args:
            subset_criteria: Optional filtering criteria for data subset
            model_type: 'lightgbm' (recommended, memory-efficient), 
                       'gradient_boosting' (HistGBR), 'random_forest', or 'ridge'
            min_records: Minimum number of records required for training
            use_sample_weights: Whether to use survey weights in training
            train_quantiles: Whether to train quantile regression models
            train_conformal: Whether to train conformal prediction wrapper
            verbose: Whether to print progress to stdout
            
        Returns:
            ModelMetadata with training results
        """
        def log(msg):
            """Print if verbose, always log."""
            logger.info(msg)
            if verbose:
                print(f"   {msg}")
        
        # Load and prepare data
        log("Step 1/7: Loading data...")
        df = self.load_data(subset_criteria)
        
        if len(df) < min_records:
            raise ValueError(
                f"Insufficient data: {len(df)} records (minimum: {min_records}). "
                "Consider broadening subset criteria."
            )
        
        log("Step 2/7: Preparing features...")
        df = self.prepare_features(df)
        
        # Check weight distribution
        total_weight = df['pwgtp'].sum()
        log(f"Total survey weight: {total_weight:,.0f}")
        
        # Prepare features and target - use only features that exist
        log("Step 3/7: Preparing train/test split...")
        available_cat_features = [f for f in self.categorical_features if f in df.columns]
        all_features = self.numeric_features + available_cat_features
        
        required_cols = all_features + ['log_wagp', 'wagp', 'pwgtp']
        df_model = df[[c for c in required_cols if c in df.columns]].dropna()
        log(f"Training samples: {len(df_model):,}")
        
        X = df_model[all_features]
        y = df_model['log_wagp']
        weights = df_model['pwgtp'] if use_sample_weights else None
        
        # Train/test split
        if weights is not None:
            X_train, X_test, y_train, y_test, w_train, w_test = train_test_split(
                X, y, weights, test_size=0.2, random_state=42
            )
        else:
            X_train, X_test, y_train, y_test = train_test_split(
                X, y, test_size=0.2, random_state=42
            )
            w_train, w_test = None, None
        
        log(f"Train size: {len(X_train):,}, Test size: {len(X_test):,}")
        
        # Create preprocessor - different approach for LightGBM vs sklearn models
        log("Step 4/7: Preprocessing features...")
        
        # Track if we're using LightGBM native categorical support
        self._use_lightgbm_native_cats = (model_type == 'lightgbm' and LIGHTGBM_AVAILABLE)
        
        if self._use_lightgbm_native_cats:
            # LightGBM: NO one-hot encoding - use native categorical support
            # This dramatically reduces memory (7422 features -> ~15 features)
            log("  Using LightGBM native categorical support (no one-hot encoding)")
            
            from sklearn.preprocessing import LabelEncoder, OrdinalEncoder
            
            # Only scale numeric features, ordinal encode categoricals
            self.preprocessor = ColumnTransformer(
                transformers=[
                    ('num', StandardScaler(), self.numeric_features),
                    ('cat', OrdinalEncoder(handle_unknown='use_encoded_value', unknown_value=-1), 
                     available_cat_features)
                ]
            )
            
            X_train_processed = self.preprocessor.fit_transform(X_train)
            X_test_processed = self.preprocessor.transform(X_test)
            
            # Track categorical feature indices for LightGBM
            n_numeric = len(self.numeric_features)
            self._categorical_feature_indices = list(range(n_numeric, X_train_processed.shape[1]))
            log(f"  Feature dimensions: {X_train_processed.shape[1]} features "
                f"({n_numeric} numeric, {len(available_cat_features)} categorical)")
        else:
            # sklearn models: Use one-hot encoding (required for tree-based sklearn models)
            log("  Using one-hot encoding for sklearn model")
            self.preprocessor = ColumnTransformer(
                transformers=[
                    ('num', StandardScaler(), self.numeric_features),
                    ('cat', OneHotEncoder(handle_unknown='ignore', sparse_output=False), 
                     available_cat_features)
                ]
            )
            
            X_train_processed = self.preprocessor.fit_transform(X_train)
            X_test_processed = self.preprocessor.transform(X_test)
            self._categorical_feature_indices = None
            log(f"  Feature dimensions: {X_train_processed.shape[1]} features")
        
        # Select and train mean model
        log(f"Step 5/7: Training {model_type} model...")
        
        if model_type == 'lightgbm' and LIGHTGBM_AVAILABLE:
            # LightGBM: Most memory-efficient, fastest for large datasets
            log(f"  Using LightGBM (memory-efficient, {N_JOBS} threads)")
            self.model = lgb.LGBMRegressor(
                n_estimators=100,
                max_depth=5,
                learning_rate=0.1,
                num_leaves=31,
                random_state=42,
                n_jobs=N_JOBS,
                verbose=-1 if not verbose else 1,
                force_col_wise=True
            )
        elif model_type == 'gradient_boosting':
            # HistGradientBoostingRegressor: Fast, no extra dependency
            log(f"  Using HistGradientBoostingRegressor ({N_JOBS} threads)")
            self.model = HistGradientBoostingRegressor(
                max_iter=100,
                max_depth=5,
                random_state=42,
                verbose=1 if verbose else 0,
                early_stopping=False
            )
        elif model_type == 'gradient_boosting_legacy':
            # Original GBR: Slow but compatible
            log("  Using legacy GradientBoostingRegressor (slow)")
            self.model = GradientBoostingRegressor(
                n_estimators=100, max_depth=5, random_state=42, verbose=1 if verbose else 0
            )
        elif model_type == 'random_forest':
            self.model = RandomForestRegressor(
                n_estimators=100, max_depth=15, random_state=42, n_jobs=-1, verbose=1 if verbose else 0
            )
        elif model_type == 'ridge':
            self.model = Ridge(alpha=1.0)
        else:
            raise ValueError(f"Unknown model type: {model_type}")
        
        # Train with or without sample weights
        # Prepare fit kwargs based on model type
        fit_kwargs = {}
        if w_train is not None:
            fit_kwargs['sample_weight'] = w_train
        
        # LightGBM: pass categorical feature indices during fit
        if self._use_lightgbm_native_cats and self._categorical_feature_indices:
            fit_kwargs['categorical_feature'] = self._categorical_feature_indices
        
        # Fit the model
        try:
            self.model.fit(X_train_processed, y_train, **fit_kwargs)
        except TypeError as e:
            # Fallback if model doesn't support all kwargs
            log(f"  Warning: fit failed with kwargs, trying basic fit: {e}")
            self.model.fit(X_train_processed, y_train)
        
        log("Main model training complete!")
        
        # =======================================================================
        # ENHANCEMENT 1: Train Quantile Regression Models (SEQUENTIAL for memory)
        # =======================================================================
        has_quantile_models = False
        if train_quantiles and model_type in ('lightgbm', 'gradient_boosting', 'gradient_boosting_legacy'):
            log("Step 6/7: Training 5 quantile models (sequential to save memory)...")
            self.quantile_models = {}
            
            for i, quantile in enumerate(QUANTILE_LEVELS):
                log(f"  Training quantile p{int(quantile*100)} ({i+1}/5)...")
                
                if model_type == 'lightgbm' and LIGHTGBM_AVAILABLE:
                    # LightGBM quantile regression - most memory efficient
                    qr_model = lgb.LGBMRegressor(
                        objective='quantile',
                        alpha=quantile,
                        n_estimators=100,
                        max_depth=5,
                        learning_rate=0.1,
                        num_leaves=31,
                        random_state=42,
                        n_jobs=N_JOBS,
                        verbose=-1,
                        force_col_wise=True
                    )
                    # Prepare fit kwargs with categorical features
                    qr_fit_kwargs = {}
                    if w_train is not None:
                        qr_fit_kwargs['sample_weight'] = w_train
                    if self._use_lightgbm_native_cats and self._categorical_feature_indices:
                        qr_fit_kwargs['categorical_feature'] = self._categorical_feature_indices
                    qr_model.fit(X_train_processed, y_train, **qr_fit_kwargs)
                else:
                    # HistGradientBoostingRegressor quantile
                    qr_model = HistGradientBoostingRegressor(
                        loss='quantile',
                        quantile=quantile,
                        max_iter=100,
                        max_depth=5,
                        random_state=42,
                        verbose=0
                    )
                    if w_train is not None:
                        qr_model.fit(X_train_processed, y_train.values, sample_weight=w_train)
                    else:
                        qr_model.fit(X_train_processed, y_train.values)
                
                self.quantile_models[quantile] = qr_model
            
            log("Quantile models complete!")
            has_quantile_models = True
        else:
            log("Step 6/7: Skipping quantile models")
        
        # =======================================================================
        # ENHANCEMENT 2: Train Conformal Prediction Wrapper (memory-safe CV)
        # =======================================================================
        has_conformal = False
        if train_conformal and MAPIE_AVAILABLE:
            log(f"Step 7/7: Training conformal prediction (5-fold CV, {N_JOBS_MEMORY_SAFE} workers)...")
            try:
                # Use LightGBM for conformal base model (most memory efficient)
                if model_type == 'lightgbm' and LIGHTGBM_AVAILABLE:
                    base_model = lgb.LGBMRegressor(
                        n_estimators=100, max_depth=5, random_state=42, 
                        n_jobs=N_JOBS_MEMORY_SAFE, verbose=-1, force_col_wise=True
                    )
                else:
                    base_model = HistGradientBoostingRegressor(
                        max_iter=100, max_depth=5, random_state=42, verbose=0
                    )
                
                # MAPIE 1.3.0+ uses CrossConformalRegressor with new API
                if MAPIE_CLASS.__name__ == 'CrossConformalRegressor':
                    # New API (MAPIE 1.3.0+)
                    self.conformal_model = MAPIE_CLASS(
                        estimator=base_model,
                        confidence_level=0.9,
                        method="plus",
                        cv=5,
                        n_jobs=N_JOBS_MEMORY_SAFE,  # Limited parallelism for memory
                        random_state=42
                    )
                    self.conformal_model.fit_conformalize(X_train_processed, y_train.values)
                else:
                    # Old API (MAPIE < 1.0)
                    self.conformal_model = MAPIE_CLASS(
                        base_model, 
                        method="plus",
                        cv=5,
                        n_jobs=N_JOBS_MEMORY_SAFE
                    )
                    self.conformal_model.fit(X_train_processed, y_train.values)
                
                has_conformal = True
                log("Conformal prediction model complete!")
            except Exception as e:
                log(f"⚠️  Conformal model failed: {e}")
                import traceback
                traceback.print_exc()
                self.conformal_model = None
        else:
            if not MAPIE_AVAILABLE:
                log("Step 7/7: Skipping conformal (MAPIE not installed)")
            else:
                log("Step 7/7: Skipping conformal prediction")
        
        # Evaluate
        log("Evaluating model performance...")
        y_pred = self.model.predict(X_test_processed)
        y_test_actual = np.expm1(y_test)
        y_pred_actual = np.expm1(y_pred)
        
        r2 = r2_score(y_test, y_pred)
        rmse = np.sqrt(mean_squared_error(y_test_actual, y_pred_actual))
        mae = mean_absolute_error(y_test_actual, y_pred_actual)
        
        log(f"R² = {r2:.4f}, RMSE = ${rmse:,.0f}, MAE = ${mae:,.0f}")
        
        # Get feature names
        cat_feature_names = self.preprocessor.named_transformers_['cat'].get_feature_names_out(
            available_cat_features
        )
        all_feature_names = list(self.numeric_features) + list(cat_feature_names)
        
        # Create metadata
        from datetime import datetime
        self.metadata = ModelMetadata(
            model_type=model_type,
            r2_score=r2,
            rmse=rmse,
            mae=mae,
            sample_size=len(df_model),
            training_date=datetime.now().isoformat(),
            feature_names=all_feature_names,
            subset_criteria=subset_criteria,
            has_quantile_models=has_quantile_models,
            has_conformal=has_conformal,
            quantile_levels=QUANTILE_LEVELS if has_quantile_models else []
        )
        
        logger.info(f"Model trained: R²={r2:.4f}, RMSE=${rmse:,.0f}, MAE=${mae:,.0f}")
        logger.info(f"  Quantile models: {has_quantile_models}, Conformal: {has_conformal}")
        
        return self.metadata
    
    def save_model(self, name: str = 'default') -> Path:
        """Save the trained model, preprocessor, and enhanced models."""
        if self.model is None or self.preprocessor is None:
            raise ValueError("No model to save. Train a model first.")
        
        model_path = self.models_dir / f'wage_model_{name}.joblib'
        preprocessor_path = self.models_dir / f'wage_preprocessor_{name}.joblib'
        metadata_path = self.models_dir / f'wage_metadata_{name}.joblib'
        quantile_path = self.models_dir / f'wage_quantile_models_{name}.joblib'
        conformal_path = self.models_dir / f'wage_conformal_{name}.joblib'
        
        joblib.dump(self.model, model_path)
        joblib.dump(self.preprocessor, preprocessor_path)
        joblib.dump(self.metadata, metadata_path)
        
        # Save quantile models if they exist
        if self.quantile_models:
            joblib.dump(self.quantile_models, quantile_path)
            logger.info(f"Quantile models saved to {quantile_path}")
        
        # Save conformal model if it exists
        if self.conformal_model is not None:
            joblib.dump(self.conformal_model, conformal_path)
            logger.info(f"Conformal model saved to {conformal_path}")
        
        logger.info(f"Model saved to {model_path}")
        return model_path
    
    def load_model(self, name: str = 'default') -> bool:
        """Load a trained model, preprocessor, and enhanced models."""
        model_path = self.models_dir / f'wage_model_{name}.joblib'
        preprocessor_path = self.models_dir / f'wage_preprocessor_{name}.joblib'
        metadata_path = self.models_dir / f'wage_metadata_{name}.joblib'
        quantile_path = self.models_dir / f'wage_quantile_models_{name}.joblib'
        conformal_path = self.models_dir / f'wage_conformal_{name}.joblib'
        
        if not model_path.exists():
            # Try legacy paths
            model_path = self.models_dir / 'wage_prediction_model.joblib'
            preprocessor_path = self.models_dir / 'wage_preprocessor.joblib'
            if not model_path.exists():
                logger.warning(f"No model found at {model_path}")
                return False
        
        self.model = joblib.load(model_path)
        self.preprocessor = joblib.load(preprocessor_path)
        
        if metadata_path.exists():
            self.metadata = joblib.load(metadata_path)
        else:
            # Create minimal metadata for legacy models
            self.metadata = ModelMetadata(
                model_type='unknown',
                r2_score=0.0,
                rmse=0.0,
                mae=0.0,
                sample_size=0,
                training_date='unknown',
                feature_names=[],
                has_quantile_models=False,
                has_conformal=False
            )
        
        # Load quantile models if they exist
        if quantile_path.exists():
            try:
                self.quantile_models = joblib.load(quantile_path)
                logger.info(f"Loaded {len(self.quantile_models)} quantile models")
            except Exception as e:
                logger.warning(f"Failed to load quantile models: {e}")
                self.quantile_models = {}
        else:
            self.quantile_models = {}
        
        # Load conformal model if it exists
        if conformal_path.exists():
            try:
                self.conformal_model = joblib.load(conformal_path)
                logger.info("Loaded conformal prediction model")
            except Exception as e:
                logger.warning(f"Failed to load conformal model: {e}")
                self.conformal_model = None
        else:
            self.conformal_model = None
        
        logger.info(f"Model loaded from {model_path}")
        return True
    
    def predict(self, input_data: PredictionInput) -> PredictionResult:
        """
        Predict wage for given input characteristics with enhanced uncertainty quantification.
        
        Args:
            input_data: PredictionInput with user characteristics and optional adjustments
            
        Returns:
            PredictionResult with predicted wage, confidence intervals, quantile predictions,
            and user-adjusted estimates
        """
        if self.model is None or self.preprocessor is None:
            raise ValueError("No model loaded. Load or train a model first.")
        
        # Calculate experience if not provided
        education_years = EDUCATION_CATEGORY_YEARS.get(input_data.education_level, 12)
        if input_data.years_experience is not None:
            experience = input_data.years_experience
        else:
            experience = max(0, input_data.age - education_years - 6)
        
        # Default occupation/industry codes if not provided
        occp_major = input_data.occupation_code or '00'
        indp_major = input_data.industry_code or '00'
        
        # Create industry×occupation interaction
        occ_ind_interaction = f"{occp_major}_{indp_major}"
        
        # Field of degree category (default to Unknown if not provided)
        fod_category = 'Unknown'
        if input_data.field_of_degree:
            # Map the field code to category - use the same logic as training
            fod_category = self._get_fod_category_for_input(input_data.field_of_degree)
        
        # Create input dataframe with all features
        input_df = pd.DataFrame([{
            'agep': input_data.age,
            'experience': experience,
            'experience_sq': experience ** 2,
            'wkhp': input_data.hours_per_week,
            'education_years': education_years,
            'sex': str(input_data.sex),
            'education_category': input_data.education_level,
            'st': str(input_data.state).zfill(2),
            'cow': str(input_data.class_of_worker),
            'occp_major': str(occp_major),
            'indp_major': str(indp_major),
            'occ_ind_interaction': occ_ind_interaction,
            'fod_category': fod_category
        }])
        
        # Preprocess and predict
        input_processed = self.preprocessor.transform(input_df)
        log_wage_pred = self.model.predict(input_processed)[0]
        wage_pred = np.expm1(log_wage_pred)
        
        # =======================================================================
        # ENHANCEMENT 1: Quantile Predictions (Full Conditional Distribution)
        # =======================================================================
        quantile_predictions = None
        if self.quantile_models:
            quantile_predictions = []
            for quantile, qr_model in self.quantile_models.items():
                log_wage_q = qr_model.predict(input_processed)[0]
                wage_q = np.expm1(log_wage_q)
                quantile_predictions.append(QuantilePrediction(
                    quantile=quantile,
                    wage=float(wage_q)
                ))
        
        # =======================================================================
        # ENHANCEMENT 2: Conformal Prediction Intervals (Valid Coverage)
        # =======================================================================
        conformal_low, conformal_high = None, None
        if self.conformal_model is not None:
            try:
                # Handle both old and new MAPIE API
                if hasattr(self.conformal_model, 'predict_interval'):
                    # New API (MAPIE 1.3.0+): predict_interval returns (point_pred, intervals)
                    # intervals shape: (n_samples, 2, n_confidence_levels) where [:, 0, :] = lower, [:, 1, :] = upper
                    _, conformal_intervals = self.conformal_model.predict_interval(input_processed)
                    conformal_low = float(np.expm1(conformal_intervals[0, 0, 0]))
                    conformal_high = float(np.expm1(conformal_intervals[0, 1, 0]))
                else:
                    # Old API (MAPIE < 1.0): predict returns (point_pred, intervals)
                    _, conformal_intervals = self.conformal_model.predict(
                        input_processed, alpha=0.1  # 90% coverage
                    )
                    conformal_low = float(np.expm1(conformal_intervals[0, 0, 0]))
                    conformal_high = float(np.expm1(conformal_intervals[0, 1, 0]))
            except Exception as e:
                logger.warning(f"Conformal prediction failed: {e}")
        
        # Fallback confidence interval (MAE-based approximation)
        mae = self.metadata.mae if self.metadata else 30000
        ci_low = max(0, wage_pred - 1.5 * mae)
        ci_high = wage_pred + 1.5 * mae
        
        # Use conformal intervals if available, otherwise MAE-based
        if conformal_low is not None:
            ci_low = max(0, conformal_low)
            ci_high = conformal_high
        
        # =======================================================================
        # ENHANCEMENT 3: User Adjustments (Negotiation, Tenure, Performance)
        # =======================================================================
        adjustment_factors = {}
        adjusted_wage = wage_pred
        
        # Tenure adjustment: ~2% per year, diminishing returns, max 20%
        if input_data.tenure_years is not None and input_data.tenure_years > 0:
            tenure_premium = 1 + (min(input_data.tenure_years, 10) * 0.02)
            adjustment_factors['tenure'] = tenure_premium
            adjusted_wage *= tenure_premium
        
        # Negotiation adjustment: ±10% based on skill (-10 to +10 scale)
        if input_data.negotiation_skill != 0:
            negotiation_factor = 1 + (input_data.negotiation_skill * 0.01)
            adjustment_factors['negotiation'] = negotiation_factor
            adjusted_wage *= negotiation_factor
        
        # Performance adjustment: Use quantile predictions if available
        # Map performance percentile (10-90) to appropriate quantile prediction
        if input_data.performance_percentile != 50 and quantile_predictions:
            perf = input_data.performance_percentile / 100
            # Find closest quantile
            closest_q = min(self.quantile_models.keys(), key=lambda q: abs(q - perf))
            for qp in quantile_predictions:
                if qp.quantile == closest_q:
                    performance_factor = qp.wage / wage_pred
                    adjustment_factors['performance'] = performance_factor
                    adjusted_wage = qp.wage
                    break
        
        return PredictionResult(
            predicted_wage=float(wage_pred),
            confidence_interval_low=float(ci_low),
            confidence_interval_high=float(ci_high),
            model_r2=self.metadata.r2_score if self.metadata else 0.0,
            sample_size=self.metadata.sample_size if self.metadata else 0,
            features_used=self.numeric_features + self.categorical_features,
            quantile_predictions=quantile_predictions,
            conformal_interval_low=conformal_low,
            conformal_interval_high=conformal_high,
            adjusted_wage=float(adjusted_wage) if adjustment_factors else None,
            adjustment_factors=adjustment_factors if adjustment_factors else None
        )
    
    def _get_fod_category_for_input(self, field_code: str) -> str:
        """Map field of degree code to category for prediction input."""
        try:
            code = int(float(field_code))
        except (ValueError, TypeError):
            return 'Unknown'
        
        # Same mapping logic as _categorize_field_of_degree
        if 2000 <= code <= 2199 or 2400 <= code <= 2599 or 3400 <= code <= 3599 or 4000 <= code <= 4199:
            return 'STEM'
        elif 6200 <= code <= 6299:
            return 'Business'
        elif 6000 <= code <= 6199:
            return 'Healthcare'
        elif 2300 <= code <= 2399:
            return 'Education'
        elif 1900 <= code <= 1999 or 2600 <= code <= 2699 or 3200 <= code <= 3299 or 4800 <= code <= 4899 or 5700 <= code <= 5799 or 6400 <= code <= 6499:
            return 'Arts & Humanities'
        elif 1500 <= code <= 1599 or 5000 <= code <= 5299:
            return 'Social Sciences'
        else:
            return 'Unknown'
    
    def get_available_options(self) -> Dict[str, Any]:
        """Get available options for input fields."""
        return {
            'states': {code: name for code, name in STATE_CODES.items()},
            'sex': SEX_VALUES,
            'education_levels': list(EDUCATION_CATEGORY_YEARS.keys()),
            'class_of_worker': COW_VALUES,
            'fields_of_degree': FIELD_OF_DEGREE_VALUES,
        }


# Singleton instance for the web service
_service_instance: Optional[WagePredictionService] = None


def get_prediction_service() -> WagePredictionService:
    """Get or create the prediction service singleton."""
    global _service_instance
    if _service_instance is None:
        _service_instance = WagePredictionService()
        # Try to load existing model
        _service_instance.load_model()
    return _service_instance
