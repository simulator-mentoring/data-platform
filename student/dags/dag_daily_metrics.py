"""
DAG: Daily Metrics Pipeline
Считает ежедневные метрики и загружает в sandbox.daily_metrics.
"""

from datetime import datetime, timedelta
from airflow import DAG
from airflow.providers.postgres.operators.postgres import PostgresOperator
from airflow.operators.python import PythonOperator
from airflow.providers.postgres.hooks.postgres import PostgresHook


default_args = {
    "owner": "student",
    "depends_on_past": False,
    "email_on_failure": False,
    "retries": 1,
    "retry_delay": timedelta(minutes=5),
}


def validate_metrics(data_interval_end, **context):
    """Check that yesterday's metrics were calculated."""
    report_date = data_interval_end.date() - timedelta(days=1)
    hook = PostgresHook(postgres_conn_id="mentoring_db")
    result = hook.get_first("""
        SELECT report_date, total_orders, total_revenue
        FROM sandbox.daily_metrics
        WHERE report_date = %s
    """, parameters=(report_date,))
    if result is None:
        raise ValueError(f"No metrics found for {report_date}. Check calculate_metrics.")

    print("Validation passed!")
    print(f"  Date:     {result[0]}")
    print(f"  Orders:   {result[1]}")
    print(f"  Revenue:  {result[2]}")


with DAG(
    dag_id="dag_daily_metrics",
    default_args=default_args,
    description="Calculate daily metrics and load into sandbox.daily_metrics",
    schedule="@daily",
    start_date=datetime(2024, 1, 1),
    catchup=False,
    tags=["mentoring", "daily_metrics"],
) as dag:

    # Task 1: Create table if not exists
    create_table = PostgresOperator(
        task_id="create_table",
        postgres_conn_id="mentoring_db",
        sql="""
            CREATE TABLE IF NOT EXISTS sandbox.daily_metrics (
                report_date      DATE PRIMARY KEY,
                total_users      INTEGER NOT NULL DEFAULT 0,
                new_users        INTEGER NOT NULL DEFAULT 0,
                total_events     INTEGER NOT NULL DEFAULT 0,
                total_orders     INTEGER NOT NULL DEFAULT 0,
                total_revenue    DECIMAL(12, 2) NOT NULL DEFAULT 0,
                avg_order_amount DECIMAL(10, 2) NOT NULL DEFAULT 0,
                created_at       TIMESTAMP DEFAULT NOW()
            );
        """,
    )

    # Task 2: Calculate metrics for yesterday
    # Дата привязана к интервалу Airflow и не меняется при повторе задачи.
    # Каждый источник даёт одну строку, даже если за день нет событий или заказов.
    calculate_metrics = PostgresOperator(
        task_id="calculate_metrics",
        postgres_conn_id="mentoring_db",
        sql="""
            WITH target AS (
                SELECT DATE '{{ data_interval_end | ds }}' - 1 AS day
            ),
            registrations AS (
                SELECT COUNT(*) AS total_users,
                       COUNT(*) FILTER (WHERE signup_date = day) AS new_users
                FROM shared_data.users CROSS JOIN target
                WHERE signup_date <= day
            ),
            activity AS (
                SELECT COUNT(*) AS total_events
                FROM shared_data.events CROSS JOIN target
                WHERE event_date >= day AND event_date < day + 1
            ),
            sales AS (
                SELECT COUNT(*) AS total_orders,
                       COALESCE(SUM(amount) FILTER (WHERE status = 'completed'), 0) AS total_revenue,
                       COALESCE(AVG(amount), 0) AS avg_order_amount
                FROM shared_data.orders CROSS JOIN target
                WHERE order_date >= day AND order_date < day + 1
            )
            INSERT INTO sandbox.daily_metrics (
                report_date, total_users, new_users, total_events,
                total_orders, total_revenue, avg_order_amount
            )
            SELECT day, total_users, new_users, total_events,
                   total_orders, total_revenue, avg_order_amount
            FROM target
            CROSS JOIN registrations
            CROSS JOIN activity
            CROSS JOIN sales
            ON CONFLICT (report_date) DO UPDATE SET
                total_users = EXCLUDED.total_users,
                new_users = EXCLUDED.new_users,
                total_events = EXCLUDED.total_events,
                total_orders = EXCLUDED.total_orders,
                total_revenue = EXCLUDED.total_revenue,
                avg_order_amount = EXCLUDED.avg_order_amount,
                created_at = NOW();
        """,
    )

    # Task 3: Validate results
    validate = PythonOperator(
        task_id="validate_results",
        python_callable=validate_metrics,
    )

    create_table >> calculate_metrics >> validate
