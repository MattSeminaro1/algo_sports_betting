defmodule BoardLiveWeb.PageController do
  use BoardLiveWeb, :controller

  def home(conn, _params) do
    render(conn, :home)
  end
end
