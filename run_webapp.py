#!/usr/bin/env python
"""
Run the PUMS Wage Estimator web application.

Usage:
    python run_webapp.py [--train] [--host HOST] [--port PORT] [--api]

Options:
    --train     Train a new model before starting the server
    --host      Host to bind to (default: 127.0.0.1)
    --port      Port to bind to (default: 8501 for Streamlit, 8000 for API)
    --api       Run the FastAPI backend instead of Streamlit UI
    --dash      Run the legacy Dash app instead of Streamlit
"""

import argparse
import subprocess
import sys
from pathlib import Path

# Add app directory to path
sys.path.insert(0, str(Path(__file__).parent / 'app'))


def train_model():
    """Train the wage prediction model with verbose progress output."""
    import time
    import logging
    from app.prediction_service import WagePredictionService
    
    # Enable verbose logging
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(message)s",
        datefmt="%H:%M:%S"
    )
    
    print("=" * 60)
    print("Training Wage Prediction Model")
    print("=" * 60)
    
    service = WagePredictionService()
    
    try:
        # Find and report data file
        data_file = service.find_latest_data_file()
        if data_file:
            print(f"\n📁 Data file: {data_file}")
            file_size_mb = data_file.stat().st_size / (1024 * 1024)
            print(f"   Size: {file_size_mb:.1f} MB")
        
        print("\n⏳ Training in progress...")
        print("   This may take several minutes for large datasets.")
        print("   Progress will be shown below:\n")
        
        start_time = time.time()
        
        metadata = service.train_model(
            model_type='lightgbm',  # Memory-efficient, handles categoricals natively
            use_sample_weights=True,
            train_quantiles=True,
            train_conformal=True
        )
        
        elapsed = time.time() - start_time
        
        print(f"\n⏱️  Training completed in {elapsed:.1f} seconds")
        print("\n" + "=" * 60)
        print("✅ Model trained successfully!")
        print("=" * 60)
        print(f"\n📊 Model Performance:")
        print(f"   R² Score:    {metadata.r2_score:.4f}")
        print(f"   RMSE:        ${metadata.rmse:,.0f}")
        print(f"   MAE:         ${metadata.mae:,.0f}")
        print(f"   Sample Size: {metadata.sample_size:,}")
        
        print(f"\n🔬 Enhanced Features:")
        print(f"   Quantile Models: {'✅ Yes' if metadata.has_quantile_models else '❌ No'}")
        print(f"   Conformal CI:    {'✅ Yes' if metadata.has_conformal else '❌ No'}")
        
        print(f"\n💾 Saving model...")
        service.save_model('default')
        print(f"   Saved to: models/wage_model_default.joblib")
        
        if metadata.has_quantile_models:
            print(f"   Saved to: models/wage_quantile_models_default.joblib")
        if metadata.has_conformal:
            print(f"   Saved to: models/wage_conformal_default.joblib")
        
        print("\n" + "=" * 60)
        
        return True
        
    except FileNotFoundError as e:
        print(f"\n❌ Error: {e}")
        print("\nPlease ensure a PUMS data file exists. Options:")
        print("  1. Run: python main.py --collect-latest person")
        print("  2. Or download manually to: data/pums_person_YYYY.csv")
        return False
        
    except Exception as e:
        import traceback
        print(f"\n❌ Error training model: {e}")
        print("\nFull traceback:")
        traceback.print_exc()
        return False


def run_streamlit(host: str = "127.0.0.1", port: int = 8501):
    """Run the Streamlit web application."""
    print("=" * 60)
    print("Starting PUMS Wage Estimator (Streamlit)")
    print("=" * 60)
    print(f"\nApp running at: http://{host}:{port}")
    print("\nPress Ctrl+C to stop the server")
    print("=" * 60)
    
    app_path = Path(__file__).parent / 'app' / 'streamlit_app.py'
    
    subprocess.run([
        sys.executable, "-m", "streamlit", "run",
        str(app_path),
        "--server.address", host,
        "--server.port", str(port),
        "--server.headless", "true"
    ])


def run_dash(host: str = "127.0.0.1", port: int = 8050):
    """Run the legacy Dash web application."""
    print("=" * 60)
    print("Starting PUMS Wage Estimator (Dash - Legacy)")
    print("=" * 60)
    print(f"\nApp running at: http://{host}:{port}")
    print("\nPress Ctrl+C to stop the server")
    print("=" * 60)
    
    # Import and run the Dash app
    from app.dash_app import app
    app.run(debug=True, host=host, port=port)


def run_api(host: str = "127.0.0.1", port: int = 8000):
    """Run the FastAPI backend server."""
    import uvicorn
    
    print("=" * 60)
    print("Starting PUMS Wage Estimator API (FastAPI)")
    print("=" * 60)
    print(f"\nAPI running at: http://{host}:{port}")
    print(f"API Documentation: http://{host}:{port}/docs")
    print("\nPress Ctrl+C to stop the server")
    print("=" * 60)
    
    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        reload=True
    )


def main():
    parser = argparse.ArgumentParser(
        description="Run the PUMS Wage Estimator web application"
    )
    parser.add_argument(
        '--train',
        action='store_true',
        help='Train a new model before starting the server'
    )
    parser.add_argument(
        '--host',
        type=str,
        default='127.0.0.1',
        help='Host to bind to (default: 127.0.0.1)'
    )
    parser.add_argument(
        '--port',
        type=int,
        default=None,
        help='Port to bind to (default: 8501 for Streamlit, 8000 for API, 8050 for Dash)'
    )
    parser.add_argument(
        '--train-only',
        action='store_true',
        help='Only train the model, do not start the server'
    )
    parser.add_argument(
        '--api',
        action='store_true',
        help='Run the FastAPI backend instead of Streamlit UI'
    )
    parser.add_argument(
        '--dash',
        action='store_true',
        help='Run the legacy Dash app instead of Streamlit'
    )
    
    args = parser.parse_args()
    
    # Train model if requested
    if args.train or args.train_only:
        success = train_model()
        if not success and args.train_only:
            sys.exit(1)
        if args.train_only:
            return
    
    # Determine which app to run
    if args.api:
        port = args.port or 8000
        run_api(host=args.host, port=port)
    elif args.dash:
        port = args.port or 8050
        run_dash(host=args.host, port=port)
    else:
        # Default: Streamlit
        port = args.port or 8501
        run_streamlit(host=args.host, port=port)


if __name__ == "__main__":
    main()
