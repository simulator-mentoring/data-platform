"""Calculate and validate one day of metrics in sandbox.daily_metrics."""

from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator
from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.providers.postgres.operators.postgres import PostgresOperator


postgres_conn_id = "mentoring_db"
# Keep the report date fixed if a run starts late or a task is retried.
report_date_template = "{{ macros.ds_add(data_interval_end | ds, -1) }}"

default_args = {
    "owner": "student",
    "depends_on_past": False,
    "retries": 1,
    "retry_delay": timedelta(minutes=5),
}


def validate_daily_metrics(report_date):
    hook = PostgresHook(postgres_conn_id=postgres_conn_id)
    row = hook.get_first(
        """
        SELECT report_date, total_orders, total_revenue
        FROM sandbox.daily_metrics
        WHERE report_date = %(report_date)s::date
        """,
        parameters={"report_date": report_date},
    )
    if row is None:
        raise ValueError(f"No daily metrics found for {report_date}")

    print(f"Validated {row[0]}: {row[1]} orders, revenue {row[2]}")


with DAG(
    dag_id="dag_daily_metrics",
    default_args=default_args,
    description="Calculate daily metrics and load into sandbox.daily_metrics",
    start_date=datetime(2024, 1, 1),
    schedule="@daily",
    catchup=False,
    tags=["mentoring", "daily_metrics"],
) as dag:
    create_table = PostgresOperator(
        task_id="create_table",
        postgres_conn_id=postgres_conn_id,
        sql="""
            CREATE SCHEMA IF NOT EXISTS sandbox;

            CREATE TABLE IF NOT EXISTS sandbox.daily_metrics (
                report_date DATE PRIMARY KEY,
                total_users INTEGER NOT NULL DEFAULT 0,
                new_users INTEGER NOT NULL DEFAULT 0,
                total_events INTEGER NOT NULL DEFAULT 0,
                total_orders INTEGER NOT NULL DEFAULT 0,
                total_revenue DECIMAL(12, 2) NOT NULL DEFAULT 0,
                avg_order_amount DECIMAL(10, 2) NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT NOW()
            );
        """,
    )

    calculate_metrics = PostgresOperator(
        task_id="calculate_metrics",
        postgres_conn_id=postgres_conn_id,
        parameters={"report_date": report_date_template},
        sql="""
            WITH target_day AS (
                SELECT %(report_date)s::date AS report_date
            ),
            user_metrics AS (
                SELECT COUNT(*) AS total_users,
                       COUNT(*) FILTER (
                           WHERE u.signup_date = d.report_date
                       ) AS new_users
                FROM target_day AS d
                JOIN shared_data.users AS u ON u.signup_date <= d.report_date
            ),
            event_metrics AS (
                SELECT COUNT(*) AS total_events
                FROM target_day AS d
                JOIN shared_data.events AS e
                    ON e.event_date >= d.report_date
                    AND e.event_date < d.report_date + 1
            ),
            order_metrics AS (
                -- The exercise uses amounts in their original currencies.
                SELECT COUNT(*) AS total_orders,
                       COALESCE(SUM(o.amount) FILTER (
                           WHERE o.status = 'completed'
                       ), 0) AS total_revenue,
                       COALESCE(ROUND(AVG(o.amount), 2), 0) AS avg_order_amount
                FROM target_day AS d
                JOIN shared_data.orders AS o
                    ON o.order_date >= d.report_date
                    AND o.order_date < d.report_date + 1
            )
            INSERT INTO sandbox.daily_metrics (
                report_date, total_users, new_users, total_events,
                total_orders, total_revenue, avg_order_amount
            )
            SELECT d.report_date, u.total_users, u.new_users, e.total_events,
                   o.total_orders, o.total_revenue, o.avg_order_amount
            FROM target_day AS d
            CROSS JOIN user_metrics AS u
            CROSS JOIN event_metrics AS e
            CROSS JOIN order_metrics AS o
            ON CONFLICT (report_date) DO UPDATE SET
                total_users = EXCLUDED.total_users,
                new_users = EXCLUDED.new_users,
                total_events = EXCLUDED.total_events,
                total_orders = EXCLUDED.total_orders,
                total_revenue = EXCLUDED.total_revenue,
                avg_order_amount = EXCLUDED.avg_order_amount;
        """,
    )

    validate_results = PythonOperator(
        task_id="validate_results",
        python_callable=validate_daily_metrics,
        op_kwargs={"report_date": report_date_template},
    )

    create_table >> calculate_metrics >> validate_results
