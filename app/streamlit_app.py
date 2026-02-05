"""
PUMS Wage Estimator - Streamlit Web Application

An interactive tool for estimating annual wages based on 
demographic and employment characteristics using Census PUMS data.

Author: Michael Johnson
Run with: streamlit run app/streamlit_app.py
"""

import streamlit as st
import pandas as pd
import numpy as np
import plotly.graph_objects as go
import plotly.express as px
from plotly.subplots import make_subplots
import joblib
from pathlib import Path
import sys
import json

# Add parent to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.codebook import (
    STATE_CODES,
    SEX_VALUES,
    COW_VALUES,
    SCHL_VALUES,
    get_education_category,
)

# =============================================================================
# Configuration
# =============================================================================

MODELS_DIR = Path(__file__).parent.parent / 'models'
DATA_DIR = Path(__file__).parent.parent / 'data'

# Default MAE for confidence intervals
DEFAULT_MAE = 33000
CI_MULTIPLIER = 1.5

# Education category to years mapping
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

EDUCATION_LEVELS = list(EDUCATION_CATEGORY_YEARS.keys())

# Occupation categories
OCCUPATION_CATEGORIES = {
    '': 'Any Occupation',
    '11': 'Management',
    '13': 'Business & Financial',
    '15': 'Computer & Mathematical',
    '17': 'Architecture & Engineering',
    '19': 'Life, Physical & Social Science',
    '21': 'Community & Social Service',
    '23': 'Legal',
    '25': 'Education & Library',
    '27': 'Arts, Entertainment & Media',
    '29': 'Healthcare Practitioners',
    '31': 'Healthcare Support',
    '33': 'Protective Service',
    '35': 'Food Preparation & Serving',
    '37': 'Building & Grounds Maintenance',
    '39': 'Personal Care & Service',
    '41': 'Sales',
    '43': 'Office & Administrative',
    '45': 'Farming, Fishing & Forestry',
    '47': 'Construction & Extraction',
    '49': 'Installation & Maintenance',
    '51': 'Production',
    '53': 'Transportation & Material Moving',
}

# Industry categories (NAICS-based 2-digit codes)
INDUSTRY_CATEGORIES = {
    '': 'Any Industry',
    '11': 'Agriculture, Forestry, Fishing',
    '21': 'Mining, Oil & Gas',
    '22': 'Utilities',
    '23': 'Construction',
    '31': 'Manufacturing - Food, Textile, Apparel',
    '32': 'Manufacturing - Wood, Paper, Chemicals',
    '33': 'Manufacturing - Metals, Machinery, Electronics',
    '42': 'Wholesale Trade',
    '44': 'Retail Trade - Motor Vehicles, Furniture',
    '45': 'Retail Trade - Electronics, Clothing, General',
    '48': 'Transportation & Warehousing',
    '51': 'Information & Media',
    '52': 'Finance & Insurance',
    '53': 'Real Estate',
    '54': 'Professional, Scientific & Technical Services',
    '55': 'Management of Companies',
    '56': 'Administrative & Support Services',
    '61': 'Educational Services',
    '62': 'Health Care & Social Assistance',
    '71': 'Arts, Entertainment & Recreation',
    '72': 'Accommodation & Food Services',
    '81': 'Other Services',
    '92': 'Public Administration',
}

# Field of Degree categories
FIELD_OF_DEGREE_CATEGORIES = {
    '': 'Not Applicable / Unknown',
    'STEM': 'STEM (Science, Technology, Engineering, Math)',
    'Business': 'Business & Economics',
    'Healthcare': 'Healthcare & Medical',
    'Education': 'Education',
    'Arts & Humanities': 'Arts, Humanities & Communications',
    'Social Sciences': 'Social Sciences & Psychology',
    'Other': 'Other Fields',
}


# =============================================================================
# Model Loading
# =============================================================================

@st.cache_resource
def load_model():
    """Load the trained model, preprocessor, metadata, and enhanced models."""
    model_path = MODELS_DIR / 'wage_model_default.joblib'
    preprocessor_path = MODELS_DIR / 'wage_preprocessor_default.joblib'
    metadata_path = MODELS_DIR / 'wage_metadata_default.joblib'
    quantile_path = MODELS_DIR / 'wage_quantile_models_default.joblib'
    conformal_path = MODELS_DIR / 'wage_conformal_default.joblib'
    
    # Try legacy paths
    if not model_path.exists():
        model_path = MODELS_DIR / 'wage_prediction_model.joblib'
        preprocessor_path = MODELS_DIR / 'wage_preprocessor.joblib'
    
    if model_path.exists() and preprocessor_path.exists():
        try:
            model = joblib.load(model_path)
            preprocessor = joblib.load(preprocessor_path)
        except (EOFError, Exception) as e:
            st.error(f"Error loading model files: {e}")
            return None, None, None, None, None
        
        # Load metadata with error handling for empty/corrupted files
        metadata = None
        if metadata_path.exists():
            try:
                # Check if file is not empty before loading
                if metadata_path.stat().st_size > 0:
                    metadata = joblib.load(metadata_path)
            except (EOFError, Exception) as e:
                # Metadata is optional, just log and continue
                st.warning(f"Could not load model metadata (using defaults): {e}")
                metadata = None
        
        # Load quantile models if available
        quantile_models = None
        if quantile_path.exists():
            try:
                if quantile_path.stat().st_size > 0:
                    quantile_models = joblib.load(quantile_path)
            except (EOFError, Exception) as e:
                pass  # Quantile models are optional
        
        # Load conformal model if available
        conformal_model = None
        if conformal_path.exists():
            try:
                if conformal_path.stat().st_size > 0:
                    conformal_model = joblib.load(conformal_path)
            except (EOFError, Exception) as e:
                pass  # Conformal model is optional
        
        return model, preprocessor, metadata, quantile_models, conformal_model
    
    return None, None, None, None, None


def predict_wage(model, preprocessor, metadata, state, age, sex, education_level, 
                 occupation_code, industry_code, field_of_degree, years_experience, 
                 hours_per_week, class_of_worker, tenure_years=None, 
                 negotiation_skill=0, performance_percentile=50,
                 quantile_models=None, conformal_model=None):
    """Predict wage based on input characteristics with enhanced features.
    
    Returns:
        tuple: (wage_pred, error, result_dict) where result_dict contains:
            - quantile_predictions: List of (quantile, wage) tuples
            - conformal_interval: (low, high) tuple or None
            - adjusted_wage: Wage after user adjustments
            - adjustment_factors: Dict of applied adjustments
    """
    if model is None or preprocessor is None:
        return None, "Model not loaded", None
    
    # Calculate education years and experience
    education_years = EDUCATION_CATEGORY_YEARS.get(education_level, 12)
    
    if years_experience is None:
        experience = max(0, age - education_years - 6)
    else:
        experience = int(years_experience)
    
    # Default values
    occp_major = occupation_code if occupation_code else '00'
    indp_major = industry_code if industry_code else '00'
    occ_ind_interaction = f"{occp_major}_{indp_major}"
    fod_category = field_of_degree if field_of_degree else 'Unknown'
    
    # Create input dataframe with enhanced features
    input_df = pd.DataFrame([{
        'agep': age,
        'experience': experience,
        'experience_sq': experience ** 2,
        'wkhp': hours_per_week,
        'education_years': education_years,
        'sex': str(sex),
        'education_category': education_level,
        'st': str(state).zfill(2),
        'cow': str(class_of_worker),
        'occp_major': str(occp_major),
        'indp_major': str(indp_major),
        'occ_ind_interaction': occ_ind_interaction,
        'fod_category': fod_category
    }])
    
    try:
        # Preprocess and predict
        input_processed = preprocessor.transform(input_df)
        log_wage_pred = model.predict(input_processed)[0]
        wage_pred = np.expm1(log_wage_pred)
        
        result = {
            'quantile_predictions': None,
            'conformal_interval': None,
            'adjusted_wage': None,
            'adjustment_factors': {}
        }
        
        # Quantile predictions if available
        if quantile_models:
            result['quantile_predictions'] = []
            for quantile, qr_model in quantile_models.items():
                log_wage_q = qr_model.predict(input_processed)[0]
                wage_q = np.expm1(log_wage_q)
                result['quantile_predictions'].append((quantile, wage_q))
        
        # Conformal prediction if available
        if conformal_model is not None:
            try:
                # MAPIE 1.3.0+ uses predict_interval instead of predict
                if hasattr(conformal_model, 'predict_interval'):
                    # New API (MAPIE 1.3.0+)
                    _, conf_intervals = conformal_model.predict_interval(input_processed)
                else:
                    # Old API (MAPIE < 1.0)
                    _, conf_intervals = conformal_model.predict(input_processed, alpha=0.1)
                conf_low = np.expm1(conf_intervals[0, 0, 0])
                conf_high = np.expm1(conf_intervals[0, 1, 0])
                result['conformal_interval'] = (max(0, conf_low), conf_high)
            except Exception as e:
                pass  # Conformal prediction failed, continue without it
        
        # Apply user adjustments
        adjusted_wage = wage_pred
        
        # Tenure adjustment: ~2% per year, max 20%
        if tenure_years is not None and tenure_years > 0:
            tenure_premium = 1 + (min(tenure_years, 10) * 0.02)
            result['adjustment_factors']['tenure'] = tenure_premium
            adjusted_wage *= tenure_premium
        
        # Negotiation adjustment: ±10%
        if negotiation_skill != 0:
            neg_factor = 1 + (negotiation_skill * 0.01)
            result['adjustment_factors']['negotiation'] = neg_factor
            adjusted_wage *= neg_factor
        
        # Performance adjustment via quantile selection
        if performance_percentile != 50 and result['quantile_predictions']:
            perf = performance_percentile / 100
            # Find closest quantile
            quantiles = [q for q, _ in result['quantile_predictions']]
            closest_q = min(quantiles, key=lambda q: abs(q - perf))
            for q, w in result['quantile_predictions']:
                if q == closest_q:
                    perf_factor = w / wage_pred
                    result['adjustment_factors']['performance'] = perf_factor
                    adjusted_wage = w * (result['adjustment_factors'].get('tenure', 1)) * (result['adjustment_factors'].get('negotiation', 1))
                    break
        
        if result['adjustment_factors']:
            result['adjusted_wage'] = adjusted_wage
        
        return wage_pred, None, result
    except Exception as e:
        return None, str(e), None


# =============================================================================
# Visualization Functions
# =============================================================================

def create_wage_breakdown_chart(annual_wage: float) -> go.Figure:
    """Create a breakdown of wage across time periods."""
    monthly = annual_wage / 12
    weekly = annual_wage / 52
    daily = annual_wage / 260  # ~260 working days/year
    hourly = annual_wage / 2080  # 40 hrs * 52 weeks
    
    fig = go.Figure(data=[
        go.Bar(
            x=['Hourly', 'Daily', 'Weekly', 'Monthly', 'Annual'],
            y=[hourly, daily, weekly, monthly, annual_wage],
            marker_color=['#636EFA', '#636EFA', '#636EFA', '#636EFA', '#00CC96'],
            text=[f'${hourly:,.2f}', f'${daily:,.0f}', f'${weekly:,.0f}', 
                  f'${monthly:,.0f}', f'${annual_wage:,.0f}'],
            textposition='outside'
        )
    ])
    
    fig.update_layout(
        title="Wage Breakdown by Time Period",
        yaxis_title="Amount ($)",
        yaxis_tickformat="$,.0f",
        showlegend=False,
        height=350
    )
    
    return fig


def create_education_wage_chart() -> go.Figure:
    """Create expected wage by education level chart (illustrative)."""
    # Typical median wages by education (BLS data approximation)
    edu_wages = {
        'Less than high school': 32000,
        'High school diploma': 42000,
        'Some college': 48000,
        "Associate's degree": 52000,
        "Bachelor's degree": 72000,
        "Master's degree": 84000,
        'Professional degree': 100000,
        'Doctorate degree': 98000
    }
    
    fig = go.Figure(data=[
        go.Bar(
            x=list(edu_wages.values()),
            y=list(edu_wages.keys()),
            orientation='h',
            marker_color='#636EFA',
            text=[f'${v:,.0f}' for v in edu_wages.values()],
            textposition='outside'
        )
    ])
    
    fig.update_layout(
        title="Median Wage by Education Level (National)",
        xaxis_title="Annual Wage ($)",
        xaxis_tickformat="$,.0f",
        showlegend=False,
        height=400
    )
    
    return fig


def create_occupation_wage_chart() -> go.Figure:
    """Create wage by occupation chart (illustrative)."""
    # Typical median wages by occupation group (BLS data approximation)
    occ_wages = {
        'Management': 110000,
        'Computer & Mathematical': 100000,
        'Legal': 95000,
        'Architecture & Engineering': 90000,
        'Healthcare Practitioners': 85000,
        'Business & Financial': 80000,
        'Education & Library': 60000,
        'Sales': 55000,
        'Office & Administrative': 45000,
        'Food Preparation & Serving': 30000,
    }
    
    colors = ['#00CC96' if v >= 80000 else '#636EFA' if v >= 50000 else '#EF553B' 
              for v in occ_wages.values()]
    
    fig = go.Figure(data=[
        go.Bar(
            x=list(occ_wages.values()),
            y=list(occ_wages.keys()),
            orientation='h',
            marker_color=colors,
            text=[f'${v:,.0f}' for v in occ_wages.values()],
            textposition='outside'
        )
    ])
    
    fig.update_layout(
        title="Median Wage by Occupation (National)",
        xaxis_title="Annual Wage ($)",
        xaxis_tickformat="$,.0f",
        showlegend=False,
        height=400
    )
    
    return fig


def create_confidence_gauge(wage: float, low: float, high: float) -> go.Figure:
    """Create a gauge chart showing the prediction with confidence interval."""
    fig = go.Figure(go.Indicator(
        mode="gauge+number+delta",
        value=wage,
        number={'prefix': "$", 'valueformat': ',.0f'},
        delta={'reference': (low + high) / 2, 'relative': False, 'valueformat': ',.0f'},
        gauge={
            'axis': {'range': [low * 0.8, high * 1.2], 'tickformat': '$,.0f'},
            'bar': {'color': "#00CC96"},
            'steps': [
                {'range': [low * 0.8, low], 'color': "rgba(239, 85, 59, 0.3)"},
                {'range': [low, high], 'color': "rgba(0, 204, 150, 0.3)"},
                {'range': [high, high * 1.2], 'color': "rgba(239, 85, 59, 0.3)"}
            ],
            'threshold': {
                'line': {'color': "red", 'width': 2},
                'thickness': 0.75,
                'value': wage
            }
        },
        title={'text': "Estimated Annual Wage"}
    ))
    
    fig.update_layout(height=300)
    return fig


def create_quantile_distribution_chart(quantile_predictions: list, mean_wage: float) -> go.Figure:
    """Create a chart showing the full wage distribution from quantile predictions.
    
    Args:
        quantile_predictions: List of (quantile, wage) tuples
        mean_wage: Mean prediction for comparison
    """
    if not quantile_predictions:
        return None
    
    # Sort by quantile
    sorted_preds = sorted(quantile_predictions, key=lambda x: x[0])
    quantiles = [f"p{int(q*100)}" for q, _ in sorted_preds]
    wages = [w for _, w in sorted_preds]
    
    # Create color gradient
    colors = ['#EF553B', '#FFA15A', '#00CC96', '#FFA15A', '#EF553B']
    
    fig = go.Figure()
    
    # Add bar chart for quantiles
    fig.add_trace(go.Bar(
        x=quantiles,
        y=wages,
        marker_color=colors,
        text=[f'${w:,.0f}' for w in wages],
        textposition='outside',
        name='Quantile Predictions'
    ))
    
    # Add horizontal line for mean
    fig.add_hline(
        y=mean_wage,
        line_dash="dash",
        line_color="#636EFA",
        annotation_text=f"Mean: ${mean_wage:,.0f}",
        annotation_position="right"
    )
    
    fig.update_layout(
        title="Wage Distribution by Percentile",
        xaxis_title="Percentile",
        yaxis_title="Annual Wage ($)",
        yaxis_tickformat="$,.0f",
        showlegend=False,
        height=350
    )
    
    return fig


def create_adjustment_breakdown_chart(base_wage: float, adjusted_wage: float, 
                                      adjustment_factors: dict) -> go.Figure:
    """Create a waterfall chart showing how adjustments affect the wage estimate."""
    if not adjustment_factors:
        return None
    
    # Build waterfall data
    labels = ['Base Estimate']
    values = [base_wage]
    text = [f'${base_wage:,.0f}']
    measure = ['absolute']
    
    cumulative = base_wage
    for factor_name, factor_value in adjustment_factors.items():
        delta = cumulative * (factor_value - 1)
        cumulative += delta
        
        label_map = {
            'tenure': 'Tenure Premium',
            'negotiation': 'Negotiation Adjustment',
            'performance': 'Performance Level'
        }
        
        labels.append(label_map.get(factor_name, factor_name.title()))
        values.append(delta)
        text.append(f'+${delta:,.0f}' if delta > 0 else f'-${abs(delta):,.0f}')
        measure.append('relative')
    
    labels.append('Adjusted Estimate')
    values.append(adjusted_wage)
    text.append(f'${adjusted_wage:,.0f}')
    measure.append('total')
    
    fig = go.Figure(go.Waterfall(
        orientation='v',
        measure=measure,
        x=labels,
        y=values,
        text=text,
        textposition='outside',
        connector={'line': {'color': '#636EFA'}},
        decreasing={'marker': {'color': '#EF553B'}},
        increasing={'marker': {'color': '#00CC96'}},
        totals={'marker': {'color': '#636EFA'}}
    ))
    
    fig.update_layout(
        title="Wage Estimate Breakdown",
        yaxis_title="Annual Wage ($)",
        yaxis_tickformat="$,.0f",
        showlegend=False,
        height=350
    )
    
    return fig


# =============================================================================
# Main Streamlit App
# =============================================================================

def main():
    st.set_page_config(
        page_title="PUMS Wage Estimator",
        page_icon="💰",
        layout="wide"
    )
    
    # Load model and enhanced components
    model, preprocessor, metadata, quantile_models, conformal_model = load_model()
    model_loaded = model is not None
    
    # Get MAE from metadata
    mae = metadata.mae if metadata and hasattr(metadata, 'mae') else DEFAULT_MAE
    
    # Check for enhanced features
    has_quantiles = quantile_models is not None and len(quantile_models) > 0
    has_conformal = conformal_model is not None
    
    # Header
    st.title("💰 PUMS Wage Estimator")
    st.markdown("""
    **Estimate annual wages based on Census Bureau survey data.**
    
    This interactive tool uses machine learning models trained on the American Community Survey (ACS) 
    Public Use Microdata Sample (PUMS) to predict wages based on demographic and employment characteristics.
    
    ---
    """)
    
    # Model status
    if model_loaded:
        features_str = []
        if has_quantiles:
            features_str.append("quantile predictions")
        if has_conformal:
            features_str.append("conformal intervals")
        
        if features_str:
            st.success(f"✅ Model loaded with enhanced features: {', '.join(features_str)}")
        else:
            st.success("✅ Model loaded successfully!")
    else:
        st.warning("⚠️ No model loaded. Please train a model first using the training script.")
    
    # ==========================================================================
    # Sidebar - Input Parameters
    # ==========================================================================
    
    with st.sidebar:
        st.header("👤 Your Information")
        st.markdown("Adjust your characteristics to see wage estimates:")
        
        # Location
        state_options = {code: name for code, name in sorted(STATE_CODES.items(), key=lambda x: x[1])}
        state = st.selectbox(
            "State",
            options=list(state_options.keys()),
            format_func=lambda x: state_options[x],
            index=list(state_options.keys()).index('06')  # Default: California
        )
        
        st.divider()
        
        # Demographics
        st.subheader("Demographics")
        age = st.slider("Age", min_value=18, max_value=85, value=35)
        sex = st.radio("Gender", options=[1, 2], format_func=lambda x: SEX_VALUES[x], horizontal=True)
        
        st.divider()
        
        # Education & Experience
        st.subheader("Education & Experience")
        education = st.selectbox("Education Level", options=EDUCATION_LEVELS, index=4)  # Default: Bachelor's
        
        # Field of degree (for college+ education)
        field_of_degree = ''
        if education in ["Associate's degree", "Bachelor's degree", "Master's degree", 
                         "Professional degree", "Doctorate degree"]:
            field_of_degree = st.selectbox(
                "Field of Degree",
                options=list(FIELD_OF_DEGREE_CATEGORIES.keys()),
                format_func=lambda x: FIELD_OF_DEGREE_CATEGORIES[x],
                help="Your college major field (affects wage estimates for specialized skills)"
            )
        
        years_experience = st.slider(
            "Years of Experience",
            min_value=0,
            max_value=50,
            value=0,
            help="Leave at 0 to estimate from age"
        )
        if years_experience == 0:
            years_experience = None
        
        st.divider()
        
        # Employment
        st.subheader("Employment")
        occupation = st.selectbox(
            "Occupation Category",
            options=list(OCCUPATION_CATEGORIES.keys()),
            format_func=lambda x: OCCUPATION_CATEGORIES[x]
        )
        
        # NEW: Industry
        industry = st.selectbox(
            "Industry",
            options=list(INDUSTRY_CATEGORIES.keys()),
            format_func=lambda x: INDUSTRY_CATEGORIES[x],
            help="Industry sector affects wages (e.g., Finance pays more than Education for same role)"
        )
        
        hours_per_week = st.slider("Hours per Week", min_value=1, max_value=80, value=40)
        class_of_worker = st.selectbox(
            "Class of Worker",
            options=list(COW_VALUES.keys()),
            format_func=lambda x: COW_VALUES[x]
        )
        
        st.divider()
        
        # =======================================================================
        # NEW: User Adjustments (for factors not in Census data)
        # =======================================================================
        st.subheader("📊 Personal Factors")
        st.caption("Adjust for factors not captured in Census data:")
        
        # Tenure at current employer
        tenure_years = st.slider(
            "Years at Current Employer",
            min_value=0,
            max_value=30,
            value=0,
            help="Tenure typically adds ~2% per year (diminishing after 10 years)"
        )
        if tenure_years == 0:
            tenure_years = None
        
        # Negotiation skill
        negotiation_skill = st.slider(
            "Negotiation Ability",
            min_value=-10,
            max_value=10,
            value=0,
            help="-10 (below average) to +10 (excellent). Research shows ~±10% wage impact."
        )
        
        # Performance percentile
        performance_percentile = st.slider(
            "Performance Level",
            min_value=10,
            max_value=90,
            value=50,
            help="How you rank vs peers: 50 = average, 90 = top performer. Uses quantile models."
        )
        
        st.divider()
        
        # Predict button
        predict_button = st.button("🔮 Estimate Wage", type="primary", use_container_width=True)
    
    # ==========================================================================
    # Main Content
    # ==========================================================================
    
    if predict_button and model_loaded:
        # Make prediction with enhanced features
        with st.spinner("Calculating wage estimate..."):
            wage, error, result = predict_wage(
                model, preprocessor, metadata,
                state=state,
                age=age,
                sex=sex,
                education_level=education,
                occupation_code=occupation,
                industry_code=industry,
                field_of_degree=field_of_degree,
                years_experience=years_experience,
                hours_per_week=hours_per_week,
                class_of_worker=class_of_worker,
                tenure_years=tenure_years,
                negotiation_skill=negotiation_skill,
                performance_percentile=performance_percentile,
                quantile_models=quantile_models,
                conformal_model=conformal_model
            )
        
        if error:
            st.error(f"Prediction error: {error}")
        elif wage:
            # Use conformal interval if available, otherwise MAE-based
            if result and result.get('conformal_interval'):
                low, high = result['conformal_interval']
            else:
                low = max(0, wage - CI_MULTIPLIER * mae)
                high = wage + CI_MULTIPLIER * mae
            
            # Store in session state for persistence
            st.session_state['wage'] = wage
            st.session_state['low'] = low
            st.session_state['high'] = high
            st.session_state['hours'] = hours_per_week
            st.session_state['result'] = result
            st.session_state['has_quantiles'] = has_quantiles
            st.session_state['performance_percentile'] = performance_percentile
    
    # Display results if available
    if 'wage' in st.session_state:
        wage = st.session_state['wage']
        low = st.session_state['low']
        high = st.session_state['high']
        hours = st.session_state['hours']
        result = st.session_state.get('result', {})
        has_quantiles_stored = st.session_state.get('has_quantiles', False)
        perf_percentile = st.session_state.get('performance_percentile', 50)
        
        st.header("📊 Wage Estimate Results")
        
        # Determine which wage to display (adjusted or base)
        adjusted_wage = result.get('adjusted_wage') if result else None
        display_wage = adjusted_wage if adjusted_wage else wage
        
        # Key Metrics Row
        col1, col2, col3, col4 = st.columns(4)
        
        with col1:
            if adjusted_wage and adjusted_wage != wage:
                st.metric(
                    label="Adjusted Estimate",
                    value=f"${adjusted_wage:,.0f}",
                    delta=f"{((adjusted_wage/wage)-1)*100:+.1f}% from base",
                    help="Includes your personal adjustments (tenure, negotiation, performance)"
                )
            else:
                st.metric(
                    label="Annual Wage",
                    value=f"${wage:,.0f}",
                    help="Predicted annual wage based on your inputs"
                )
        
        with col2:
            monthly = display_wage / 12
            st.metric(
                label="Monthly",
                value=f"${monthly:,.0f}",
                help="Annual wage divided by 12"
            )
        
        with col3:
            hourly = display_wage / (hours * 52)
            st.metric(
                label="Hourly (est.)",
                value=f"${hourly:,.2f}",
                help=f"Based on {hours} hours/week"
            )
        
        with col4:
            # Check if conformal interval was used
            is_conformal = result and result.get('conformal_interval')
            interval_type = "90% CI (conformal)" if is_conformal else "Approx. CI"
            help_text = "90% confidence interval with statistical coverage guarantee" if is_conformal else "Approximate confidence interval based on model error"
            # Use caption + large text to match st.metric styling without parsing issues
            st.caption(interval_type)
            st.markdown(f"<h3 style='margin-top: -10px;'>${low:,.0f} – ${high:,.0f}</h3>", unsafe_allow_html=True)
            st.caption(f"ℹ️ {help_text}")
        
        st.divider()
        
        # Visualization Tabs - Enhanced
        tab1, tab2, tab3, tab4 = st.tabs(["📈 Your Estimate", "📊 Distribution", "🎯 Benchmarks", "📋 Details"])
        
        with tab1:
            col_left, col_right = st.columns(2)
            
            with col_left:
                st.plotly_chart(
                    create_confidence_gauge(display_wage, low, high),
                    use_container_width=True
                )
            
            with col_right:
                st.plotly_chart(
                    create_wage_breakdown_chart(display_wage),
                    use_container_width=True
                )
            
            # Show adjustment breakdown if applicable
            if result and result.get('adjustment_factors'):
                st.subheader("💡 Adjustment Breakdown")
                adj_chart = create_adjustment_breakdown_chart(
                    wage, adjusted_wage, result['adjustment_factors']
                )
                if adj_chart:
                    st.plotly_chart(adj_chart, use_container_width=True)
                
                st.caption("""
                *Adjustments are estimates based on labor economics research. 
                Tenure premium: ~2%/year (max 20%). Negotiation: ±10%. 
                Performance uses quantile predictions if available.*
                """)
            
            # Summary card
            summary_text = f"""
            **Your Estimated Annual Wage: ${display_wage:,.0f}**
            
            Based on your inputs:
            - 📍 **Location:** {STATE_CODES.get(state, state)}
            - 🎓 **Education:** {education}
            - 💼 **Occupation:** {OCCUPATION_CATEGORIES.get(occupation, 'Any')}
            - 🏢 **Industry:** {INDUSTRY_CATEGORIES.get(industry, 'Any')}
            - ⏰ **Hours/Week:** {hours}
            """
            
            if adjusted_wage and adjusted_wage != wage:
                summary_text += f"""
            
            **Adjustments Applied:**
            - Base estimate: ${wage:,.0f}
            """
                factors = result.get('adjustment_factors', {})
                if 'tenure' in factors:
                    summary_text += f"- Tenure premium: +{(factors['tenure']-1)*100:.0f}%\n"
                if 'negotiation' in factors:
                    summary_text += f"- Negotiation: {(factors['negotiation']-1)*100:+.0f}%\n"
                if 'performance' in factors:
                    summary_text += f"- Performance (p{perf_percentile}): {(factors['performance']-1)*100:+.0f}%\n"
            
            summary_text += f"""
            
            This estimate falls within a range of **${low:,.0f} - ${high:,.0f}**.
            """
            
            st.info(summary_text)
        
        with tab2:
            st.subheader("📊 Wage Distribution by Performance Level")
            
            if result and result.get('quantile_predictions'):
                quantile_chart = create_quantile_distribution_chart(
                    result['quantile_predictions'], wage
                )
                if quantile_chart:
                    st.plotly_chart(quantile_chart, use_container_width=True)
                
                # Interpretation guide
                st.markdown("""
                **How to interpret this chart:**
                
                | Percentile | Meaning |
                |------------|---------|
                | **p10** | Bottom 10% of workers with your profile earn below this |
                | **p25** | Bottom 25% (1st quartile) |
                | **p50** | Median - half earn more, half earn less |
                | **p75** | Top 25% earn above this |
                | **p90** | Top 10% of performers |
                
                *Your performance slider maps to these percentiles. p50 = average performer, 
                p90 = top performer in your field.*
                """)
                
                # Show quantile values
                st.subheader("Percentile Values")
                q_cols = st.columns(5)
                for i, (q, w) in enumerate(sorted(result['quantile_predictions'])):
                    with q_cols[i]:
                        st.metric(f"p{int(q*100)}", f"${w:,.0f}")
            else:
                st.info("""
                **Quantile predictions not available.**
                
                To see the full wage distribution, retrain the model with `train_quantiles=True`.
                This shows where you might fall in the wage distribution based on your performance level.
                """)
        
        with tab3:
        
            col_left, col_right = st.columns(2)
            
            with col_left:
                st.plotly_chart(
                    create_education_wage_chart(),
                    use_container_width=True
                )
            
            with col_right:
                st.plotly_chart(
                    create_occupation_wage_chart(),
                    use_container_width=True
                )
            
            st.caption("""
            *Benchmark data represents national median wages from Bureau of Labor Statistics. 
            Your actual estimate accounts for your specific combination of factors including 
            location, experience, industry, and hours worked.*
            """)
        
        with tab4:
            st.subheader("Model Information")
            
            if metadata:
                col1, col2, col3, col4 = st.columns(4)
                
                with col1:
                    r2 = getattr(metadata, 'r2_score', 'N/A')
                    st.metric("R² Score", f"{r2:.3f}" if isinstance(r2, float) else r2)
                
                with col2:
                    rmse = getattr(metadata, 'rmse', 'N/A')
                    st.metric("RMSE", f"${rmse:,.0f}" if isinstance(rmse, float) else rmse)
                
                with col3:
                    st.metric("MAE", f"${mae:,.0f}")
                
                with col4:
                    sample_size = getattr(metadata, 'sample_size', 'N/A')
                    st.metric("Sample Size", f"{sample_size:,}" if isinstance(sample_size, int) else sample_size)
            
            # Show enhanced model capabilities
            st.markdown("---")
            st.subheader("🔬 Enhanced Features")
            
            col1, col2, col3 = st.columns(3)
            with col1:
                if has_quantiles_stored:
                    st.success("✅ Quantile Regression")
                    st.caption("Full conditional distribution")
                else:
                    st.warning("❌ Quantile Regression")
                    st.caption("Retrain with train_quantiles=True")
            
            with col2:
                is_conformal = result and result.get('conformal_interval')
                if is_conformal:
                    st.success("✅ Conformal Prediction")
                    st.caption("Valid 90% coverage guarantee")
                else:
                    st.warning("❌ Conformal Prediction")
                    st.caption("Install MAPIE: pip install mapie")
            
            with col3:
                st.success("✅ User Adjustments")
                st.caption("Tenure, negotiation, performance")
            
            st.markdown("---")
            
            # Export functionality
            st.subheader("📥 Export Results")
            
            export_data = {
                "predicted_wage": wage,
                "adjusted_wage": adjusted_wage,
                "confidence_interval": {"low": low, "high": high},
                "is_conformal_interval": result and result.get('conformal_interval') is not None,
                "inputs": {
                    "state": state,
                    "state_name": STATE_CODES.get(state, state),
                    "age": age,
                    "gender": SEX_VALUES.get(sex, sex),
                    "education": education,
                    "field_of_degree": field_of_degree if field_of_degree else None,
                    "occupation": OCCUPATION_CATEGORIES.get(occupation, occupation),
                    "industry": INDUSTRY_CATEGORIES.get(industry, industry),
                    "hours_per_week": hours,
                    "class_of_worker": COW_VALUES.get(class_of_worker, class_of_worker),
                    "tenure_years": tenure_years,
                    "negotiation_skill": negotiation_skill,
                    "performance_percentile": perf_percentile
                },
                "adjustment_factors": result.get('adjustment_factors') if result else None,
                "quantile_predictions": {
                    f"p{int(q*100)}": w for q, w in result.get('quantile_predictions', [])
                } if result and result.get('quantile_predictions') else None
            }
            
            st.download_button(
                label="Download Results (JSON)",
                data=json.dumps(export_data, indent=2, default=str),
                file_name="wage_estimate.json",
                mime="application/json"
            )
    
    elif not model_loaded:
        st.info("👈 **Load or train a model first**, then fill in your information in the sidebar and click 'Estimate Wage'")
    else:
        st.info("👈 **Fill in your information in the sidebar** and click 'Estimate Wage' to see your predicted wage")
    
    # ==========================================================================
    # Methodology Section
    # ==========================================================================
    
    with st.expander("📚 Methodology & Data Sources"):
        st.markdown("""
        ### Data Source
        
        This tool uses the **American Community Survey (ACS) Public Use Microdata Sample (PUMS)** 
        from the U.S. Census Bureau. PUMS provides individual-level data on:
        - Demographics (age, sex, education, field of degree)
        - Employment (occupation, industry, hours worked)
        - Income (wages, self-employment income)
        - Geography (state, PUMA region)
        
        ### Model Architecture
        
        The wage prediction model uses **Gradient Boosting Regression** with the following features:
        
        | Feature | Description |
        |---------|-------------|
        | Age | Current age in years |
        | Experience | Calculated as age - education years - 6 |
        | Education | Highest degree attained |
        | Field of Degree | College major category (STEM, Business, Healthcare, etc.) |
        | State | Geographic location (accounts for cost-of-living) |
        | Occupation | 2-digit SOC occupation code |
        | Industry | 2-digit NAICS industry code |
        | Occ×Industry | Interaction feature (captures role+sector effects) |
        | Hours/Week | Usual hours worked per week |
        | Class of Worker | Private, government, self-employed |
        
        ### Enhanced Prediction Features
        
        #### 1. Quantile Regression
        Instead of just predicting the mean wage, we train separate models for different 
        percentiles (10th, 25th, 50th, 75th, 90th). This shows the **full conditional 
        distribution** of wages for your profile.
        
        - **p10**: Bottom 10% of workers with your characteristics earn below this
        - **p50**: Median wage (half earn more, half earn less)
        - **p90**: Top performers (10%) earn above this
        
        #### 2. Conformal Prediction
        Traditional confidence intervals often have poor coverage (the stated 95% CI may 
        only contain the true value 80% of the time). **Conformal prediction** provides 
        mathematically guaranteed coverage using the MAPIE library.
        
        #### 3. User Adjustments
        Since Census data doesn't capture individual factors, you can adjust for:
        
        | Factor | Research Basis | Adjustment |
        |--------|----------------|------------|
        | **Tenure** | Job tenure correlates with ~2%/year wage growth | +2%/year, max 20% |
        | **Negotiation** | Studies show ~10% wage variation from negotiation | ±10% |
        | **Performance** | Maps to quantile predictions | Use quantile model output |
        
        ### Model Training
        
        - **Target Variable:** Log-transformed wages (natural log of annual wage)
        - **Sample Weights:** Uses PWGTP (person weight) for population-representative training
        - **Cross-Validation:** 5-fold CV with survey weights
        - **Quantile Models:** Separate GBR with `loss='quantile'` for each percentile
        - **Conformal:** MAPIE with Jackknife+ method for valid coverage
        
        ### Remaining Limitations
        
        Even with enhancements, this model cannot fully account for:
        - **Specific employer**: Google vs. small startup (use industry as proxy)
        - **Negotiation skill**: User self-assessment is subjective
        - **Specialized skills**: Field of degree is a rough proxy
        - **Local market conditions**: State-level only, not city-level
        
        The user adjustment sliders help acknowledge these limitations transparently 
        rather than hiding them.
        
        ### References
        
        - [Census PUMS Documentation](https://www.census.gov/programs-surveys/acs/microdata/documentation.html)
        - [Bureau of Labor Statistics - Occupational Wages](https://www.bls.gov/oes/)
        - [MAPIE: Conformal Prediction](https://mapie.readthedocs.io/)
        - [Quantile Regression in scikit-learn](https://scikit-learn.org/stable/auto_examples/ensemble/plot_gradient_boosting_quantile.html)
        
        ---
        *Model trained on ACS PUMS 2023 data with enhanced uncertainty quantification*
        """)
    
    # ==========================================================================
    # Footer
    # ==========================================================================
    
    st.divider()
    st.caption("""
    **About this tool:** A demonstration of machine learning applied to Census Bureau survey data 
    for wage estimation. Built to showcase data science skills including feature engineering, 
    gradient boosting, and interactive visualization.
    
    [GitHub](https://github.com/johnsondatascience) | 
    [LinkedIn](https://linkedin.com/in/data-arts-data-science) |
    Built by Michael Johnson
    """)


if __name__ == "__main__":
    main()
